from __future__ import annotations

import itertools
import logging
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url

from app.config import PROJECT_ROOT, Settings
from app.etl.cli import evaluate_pipeline_health, run_chain_pipeline
from app.etl.downloader import PRICE_FULL_NAME_RE, IlSupermarketDownloader
from app.etl.loader import (
    ensure_active_v1_chains,
    ensure_chain,
    ingest_price_full_file,
    ingest_promo_full_file,
    ingest_stores_file,
    sync_store_coordinates,
)
from app.etl.normalize import resolve_product_canonical
from app.main import RedactingAccessLogFilter, app
from tests.test_etl_and_api_m1 import (  # noqa: F401
    FIXTURES,
    _assert_safe_test_db_name,
    _test_sqlalchemy_url,
    isolated_test_db,
)

DATA_DIR = PROJECT_ROOT / "data"


def test_special_chars_in_postgres_password_are_url_encoded() -> None:
    s = Settings(
        _env_file=None,
        database_url="",
        postgres_user="super_user",
        postgres_password="p@ss:w/rd#1%2",
        postgres_host="db",
        postgres_port=5432,
        postgres_db="supermarket",
    )
    parsed_sa = make_url(s.database_url)
    parsed_pg = make_url(s.psycopg_dsn)
    assert parsed_sa.username == "super_user"
    assert parsed_sa.password == "p@ss:w/rd#1%2"
    assert parsed_sa.host == "db"
    assert parsed_pg.drivername == "postgresql"
    assert parsed_pg.password == "p@ss:w/rd#1%2"

    with pytest.raises(ValueError):
        _assert_safe_test_db_name("supermarket", "supermarket")
    with pytest.raises(ValueError):
        _assert_safe_test_db_name("supermarket_test", "supermarket_test")


def test_access_log_filter_redacts_lat_lng_in_uvicorn_args_and_msg() -> None:
    flt = RedactingAccessLogFilter()
    rec = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=(
            "127.0.0.1:54321",
            "GET",
            "/api/v1/stores/nearby?lat=32.0158&lng=34.7874&radius_km=5",
            "1.1",
            200,
        ),
        exc_info=None,
    )
    assert flt.filter(rec) is True
    rendered = rec.getMessage()
    assert "32.0158" not in rendered
    assert "34.7874" not in rendered
    assert "lat=[REDACTED]" in rendered
    assert "lng=[REDACTED]" in rendered
    assert "radius_km=5" in rendered


def test_downloader_pick_latest_per_store_preserves_subchain_and_prevents_collision() -> None:
    # Colliding store_code '005' in sub-chain '001' (tracked) vs '009' (untracked, newer timestamp)
    f_tracked = "PriceFull7290027600007-001-005-20261130-080000.gz"
    f_untracked_newer = "PriceFull7290027600007-009-005-20261130-110000.gz"
    # Unique store_code '124' where Stores XML had sub-chain '8' and PriceFull uses '002'
    f_universe = "PriceFull7290027600007-002-124-20261130-090000.gz"

    picked = IlSupermarketDownloader._pick_latest_per_store(
        [f_tracked, f_untracked_newer, f_universe],
        PRICE_FULL_NAME_RE,
        {("1", "5"), ("8", "124")},
        expected_chain_id="7290027600007",
    )
    assert f_tracked in picked
    assert f_untracked_newer not in picked
    assert f_universe in picked


def test_canonical_resolution_is_order_independent_on_ties() -> None:
    observations: list[dict[str, object]] = [
        {
            "chain_id": "7290058140886",
            "raw_name": "יוגורט ביו א 200",
            "unit_qty": "גרם",
            "quantity": "200",
            "unit_of_measure": "",
        },
        {
            "chain_id": "7290803800003",
            "raw_name": "יוגורט ביו ב 200",
            "unit_qty": "גרם",
            "quantity": "204",
            "unit_of_measure": "",
        },
        {
            "chain_id": "7290055700007",
            "raw_name": "יוגורט ביו ג 200",
            "unit_qty": "גרם",
            "quantity": "202",
            "unit_of_measure": "",
        },
    ]
    baseline = resolve_product_canonical(observations)
    for perm in itertools.permutations(observations):
        res = resolve_product_canonical(list(perm))
        assert res["display_name"] == baseline["display_name"]
        assert res["normalized_amount"] == baseline["normalized_amount"] == Decimal("202")
        assert res["normalized_unit"] == baseline["normalized_unit"] == "g"
        assert res["size_conflict"] == baseline["size_conflict"] is False


def test_download_failure_does_not_fallback_to_stale_files_and_fails_health(
    isolated_test_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from app.config import get_settings
    from app.etl.downloader import IlSupermarketDownloader

    dsn = isolated_test_db
    with psycopg.connect(dsn) as conn:
        cid = ensure_chain(conn, "RAMI_LEVY")
        ingest_stores_file(
            conn,
            FIXTURES / "Stores7290058140886-000-20261127-050500.xml",
            cid,
            cbs_csv=DATA_DIR / "cbs_localities.csv",
            coordinates_csv=DATA_DIR / "store_coordinates.csv",
        )

    # Put a stale local PriceFull file in raw/RAMI_LEVY before running pipeline
    fake_raw = tmp_path / "raw"
    chain_dir = fake_raw / "RAMI_LEVY"
    chain_dir.mkdir(parents=True)
    stale_pf = chain_dir / "PriceFull7290058140886-001-050-20261125-080000.xml"
    stale_pf.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID>"
        "<Items><Item><ItemCode>7290000042442</ItemCode><ItemName>חלב</ItemName>"
        "<bIsWeighted>0</bIsWeighted><ItemPrice>6.90</ItemPrice></Item></Items></Root>",
        encoding="utf-8",
    )
    monkeypatch.setattr(get_settings(), "raw_dir", fake_raw)
    monkeypatch.setattr(get_settings(), "database_url", _test_sqlalchemy_url())

    def _fail_download(*_args, **_kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError("Simulated portal outage")

    monkeypatch.setattr(IlSupermarketDownloader, "download_daily_for_stores", _fail_download)

    outcomes = run_chain_pipeline(
        "RAMI_LEVY",
        skip_download=False,
        include_promos=True,
        include_stores=False,
    )
    # 12 tracked Rami Levy stores in store_coordinates.csv * 2 file types = 24 FAILED outcomes, 0 stale files ingested
    assert len(outcomes) == 24
    assert all(o["status"] == "FAILED" for o in outcomes)
    healthy, ratio = evaluate_pipeline_health(outcomes, required_chains=("RAMI_LEVY",))
    assert healthy is False
    assert ratio == 0.0

    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM store_prices;")
            assert cur.fetchone()[0] == 0


def test_empty_or_corrupt_promofull_preserves_existing_promos(
    isolated_test_db: str, tmp_path: Path  # noqa: F811
) -> None:
    dsn = isolated_test_db
    valid_promo = tmp_path / "PromoFull7290058140886-001-050-20261130-080000.xml"
    valid_promo.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID>"
        "<Promotions><Promotion><PromotionID>9001</PromotionID>"
        "<PromotionDescription>2 ב-10</PromotionDescription>"
        "<PromotionEndDateTime>2027-12-31T23:59:00</PromotionEndDateTime>"
        "<ClubID>0</ClubID>"
        "<PromotionItems><Item><ItemCode>7290000042442</ItemCode><bIsWeighted>0</bIsWeighted></Item></PromotionItems>"
        "</Promotion></Promotions></Root>",
        encoding="utf-8",
    )
    empty_promo = tmp_path / "PromoFull7290058140886-001-050-20261130-090000.xml"
    empty_promo.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID>"
        "<Promotions></Promotions></Root>",
        encoding="utf-8",
    )
    no_root_promo = tmp_path / "PromoFull7290058140886-001-050-20261130-100000.xml"
    no_root_promo.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID></Root>",
        encoding="utf-8",
    )

    with psycopg.connect(dsn) as conn:
        cid = ensure_chain(conn, "RAMI_LEVY")
        ingest_stores_file(
            conn,
            FIXTURES / "Stores7290058140886-000-20261127-050500.xml",
            cid,
            cbs_csv=DATA_DIR / "cbs_localities.csv",
            coordinates_csv=DATA_DIR / "store_coordinates.csv",
        )
        ok_out = ingest_promo_full_file(conn, valid_promo, cid)
        assert ok_out.status == "SUCCESS"
        assert ok_out.rows_loaded == 1

        bad_empty = ingest_promo_full_file(conn, empty_promo, cid)
        assert bad_empty.status == "FAILED"

        bad_noroot = ingest_promo_full_file(conn, no_root_promo, cid)
        assert bad_noroot.status == "FAILED"

        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM store_promo_flags;")
            assert cur.fetchone()[0] == 1


def test_missing_or_invalid_coordinates_csv_preserves_tracked_stores(
    isolated_test_db: str, tmp_path: Path, caplog: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    dsn = isolated_test_db
    with psycopg.connect(dsn) as conn:
        cid = ensure_chain(conn, "RAMI_LEVY")
        ingest_stores_file(
            conn,
            FIXTURES / "Stores7290058140886-000-20261127-050500.xml",
            cid,
            cbs_csv=DATA_DIR / "cbs_localities.csv",
            coordinates_csv=DATA_DIR / "store_coordinates.csv",
        )

        with pytest.raises(FileNotFoundError):
            sync_store_coordinates(conn, tmp_path / "does_not_exist.csv")

        empty_csv = tmp_path / "empty.csv"
        empty_csv.write_text("chain_id,sub_chain_id,store_code,lat,lng,source,match_quality\n", encoding="utf-8")
        with pytest.raises(ValueError):
            sync_store_coordinates(conn, empty_csv)

        bad_lat_csv = tmp_path / "bad_lat.csv"
        bad_lat_csv.write_text(
            "chain_id,sub_chain_id,store_code,lat,lng,source,match_quality\n"
            "7290058140886,1,50,199.5,34.79,osm,precise\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError):
            sync_store_coordinates(conn, bad_lat_csv)

        # Tracked stores MUST remain intact after all failed coordinate sync attempts
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM stores WHERE is_tracked = TRUE;")
            assert cur.fetchone()[0] == 2

        # With strict_all_rows=False (default), partially unmatched rows succeed for matched stores AND log an explicit WARNING
        partial_csv = tmp_path / "partial_unmatched.csv"
        partial_csv.write_text(
            "chain_id,sub_chain_id,store_code,lat,lng,source,match_quality\n"
            "7290058140886,1,50,32.024538,34.798808,osm,precise\n"
            "7290058140886,1,999,32.010000,34.780000,osm,precise\n",
            encoding="utf-8",
        )
        with caplog.at_level(logging.WARNING, logger="app.etl.loader"):
            updated = sync_store_coordinates(conn, partial_csv, strict_all_rows=False)
        assert updated == 1
        assert any(
            "1/2 CSV store rows" in rec.getMessage() and "7290058140886:1:999" in rec.getMessage()
            for rec in caplog.records
        )


def test_price_history_lookup_index_matches_desc_ddl() -> None:
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateIndex

    from app.models import PriceHistory

    idx = next(i for i in PriceHistory.__table__.indexes if i.name == "idx_price_history_lookup")
    ddl = str(CreateIndex(idx).compile(dialect=postgresql.dialect()))
    assert "recorded_at DESC" in ddl


def test_freshness_separates_pricefull_from_stores_and_privacy_headers_work(
    isolated_test_db: str, tmp_path: Path  # noqa: F811
) -> None:
    dsn = isolated_test_db
    pf_50 = tmp_path / "PriceFull7290058140886-001-050-20261130-080000.xml"
    pf_50.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID>"
        "<Items><Item><ItemCode>7290000042442</ItemCode><ItemName>חלב תנובה 3% 1 ליטר</ItemName>"
        "<bIsWeighted>0</bIsWeighted><UnitQty>ליטר</UnitQty><Quantity>1</Quantity>"
        "<ItemPrice>7.10</ItemPrice></Item></Items></Root>",
        encoding="utf-8",
    )
    promo_50 = tmp_path / "PromoFull7290058140886-001-050-20261130-080500.xml"
    promo_50.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID>"
        "<Promotions><Promotion><PromotionID>501</PromotionID><PromotionDescription>מבצע חלב</PromotionDescription>"
        "<PromotionEndDateTime>2027-12-31T23:59:00</PromotionEndDateTime><ClubID>0</ClubID>"
        "<PromotionItems><Item><ItemCode>7290000042442</ItemCode><bIsWeighted>0</bIsWeighted></Item></PromotionItems>"
        "</Promotion></Promotions></Root>",
        encoding="utf-8",
    )

    with psycopg.connect(dsn) as conn:
        ensure_active_v1_chains(conn)
        cid = ensure_chain(conn, "RAMI_LEVY")
        ingest_stores_file(
            conn,
            FIXTURES / "Stores7290058140886-000-20261127-050500.xml",
            cid,
            cbs_csv=DATA_DIR / "cbs_localities.csv",
            coordinates_csv=DATA_DIR / "store_coordinates.csv",
        )
        assert ingest_price_full_file(conn, pf_50, cid).status == "SUCCESS"
        assert ingest_promo_full_file(conn, promo_50, cid).status == "SUCCESS"

        # Backdate ONLY PriceFull + store.last_synced_at by 96h, keeping Stores & PromoFull fresh today!
        # Also mark product size_conflict = TRUE to test unit-price suppression.
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE ingestion_files SET processed_at = NOW() - INTERVAL '96 hours' "
                "WHERE chain_id = %s AND file_type = 'PriceFull';",
                (cid,),
            )
            cur.execute(
                "UPDATE stores SET last_synced_at = NOW() - INTERVAL '96 hours' WHERE chain_id = %s;",
                (cid,),
            )
            cur.execute("UPDATE products SET size_conflict = TRUE WHERE barcode = '7290000042442';")
        conn.commit()

    client = TestClient(app)
    assert client.get("/health").status_code == 200

    # Freshness MUST report is_stale=True even though Stores & PromoFull ran today
    r_fresh = client.get("/api/v1/system/freshness")
    assert r_fresh.status_code == 200
    chains_by_cid = {c["chain_id"]: c for c in r_fresh.json()["chains"]}
    rl_fresh = chains_by_cid["7290058140886"]
    assert rl_fresh["is_stale"] is True
    assert rl_fresh["is_promo_stale"] is False
    assert rl_fresh["last_promo_run"] is not None
    assert rl_fresh["last_stores_run"] is not None

    # Chain with no PromoFull history at all (last_promo_run=None) MUST report is_promo_stale=True
    yoh_fresh = chains_by_cid["7290803800003"]
    assert yoh_fresh["last_promo_run"] is None
    assert yoh_fresh["is_promo_stale"] is True

    # Lone lat without lng MUST fail with 422
    assert client.get("/api/v1/products/search?q=חלב&lat=32.0158").status_code == 422
    assert client.get("/api/v1/stores/nearby", headers={"X-User-Lat": "32.0158"}).status_code == 422

    # Privacy headers work without lat/lng in URL
    r_nearby = client.get(
        "/api/v1/stores/nearby?radius_km=5",
        headers={"X-User-Lat": "32.0158", "X-User-Lng": "34.7874"},
    )
    assert r_nearby.status_code == 200
    assert len(r_nearby.json()) == 2

    # Out-of-radius search (Haifa) returns 0 products instead of empty-price cards
    r_haifa_search = client.get(
        "/api/v1/products/search?q=חלב&radius_km=5",
        headers={"X-User-Lat": "32.7940", "X-User-Lng": "34.9896"},
    )
    assert r_haifa_search.status_code == 200
    assert r_haifa_search.json()["products"] == []

    # In-radius search via headers returns product, and size_conflict suppresses price_per_100
    r_holon_search = client.get(
        "/api/v1/products/search?q=חלב&radius_km=5",
        headers={"X-User-Lat": "32.0158", "X-User-Lng": "34.7874"},
    )
    assert r_holon_search.status_code == 200
    prods = r_holon_search.json()["products"]
    assert len(prods) == 1
    assert prods[0]["size_conflict"] is True
    assert prods[0]["store_prices"][0]["price_per_100"] is None
