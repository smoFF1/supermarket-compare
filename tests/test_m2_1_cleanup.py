from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api.v1 import compute_system_freshness, select_category_candidates
from app.config import APP_VERSION, PROJECT_ROOT, Settings, get_settings
from app.db import get_db
from app.etl import cli as etl_cli
from app.etl import images as images_mod
from app.etl.images import (
    JPEG_MAGIC,
    PACKSHOT_URL_TEMPLATES,
    PACKSHOT_USER_AGENT,
    PolitePackshotFetcher,
    cache_product_images_to_disk,
    local_image_disk_path,
    save_image_bytes_atomic,
)
from app.etl.loader import (
    ensure_active_v1_chains,
    ensure_chain,
    ingest_price_full_file,
    ingest_stores_file,
    sync_store_coordinates,
)
from app.etl.normalize import ISRAEL_TZ, extract_package_size
from app.main import app
from app.worker import job_daily_prices_and_promos
from tests.test_etl_and_api_m1 import FIXTURES, _test_sqlalchemy_url, isolated_test_db  # noqa: F401

DATA_DIR = PROJECT_ROOT / "data"


def test_m2_1_extract_package_size_multiplies_unit_count_by_single_size() -> None:
    # Real-looking Israeli multipacks stating unit count + single-unit weight/volume without 'X'/'*'
    s_tuna = extract_package_size("1.00", "יחידות", "יחידות", "מארז טונה בשמן 140 גרם 4 יח'")
    assert (s_tuna.normalized_amount, s_tuna.normalized_unit, s_tuna.pack_count, s_tuna.size_source) == (
        Decimal("560.00"),
        "g",
        4,
        "NAME_REGEX",
    )

    s_bars = extract_package_size("1", "יחידות", "יחידה", "חטיף נייטשר וואלי שיבולת שועל ודבש 5 יחידות 42 גרם")
    assert (s_bars.normalized_amount, s_bars.normalized_unit, s_bars.pack_count) == (
        Decimal("210.00"),
        "g",
        5,
    )

    s_drinks = extract_package_size(None, None, None, 'שישיית משקה איזוטוני 6 יח\' 500 מ"ל')
    assert (s_drinks.normalized_amount, s_drinks.normalized_unit, s_drinks.pack_count) == (
        Decimal("3000.00"),
        "ml",
        6,
    )

    # Also handles XML reporting the single-can weight (140g) while name specifies 4 units
    s_xml_single = extract_package_size("140", "גרם", "100 גרם", "טונה בשמן 140 גרם 4 יח'")
    assert (s_xml_single.normalized_amount, s_xml_single.normalized_unit, s_xml_single.pack_count) == (
        Decimal("560.00"),
        "g",
        4,
    )

    # Does NOT double-multiply when XML already reported the 560g total weight
    s_xml_total = extract_package_size("560", "גרם", "100 גרם", "טונה בשמן 140 גרם 4 יח'")
    assert (s_xml_total.normalized_amount, s_xml_total.normalized_unit, s_xml_total.pack_count) == (
        Decimal("560.00"),
        "g",
        4,
    )


def test_m2_1_polite_fetcher_honest_ua_robots_rate_limit_and_stop_on_403_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Pricez completely removed; honest User-Agent with version + repo URL
    assert all("pricez" not in tmpl.lower() for tmpl in PACKSHOT_URL_TEMPLATES)
    assert all("img.rami-levy.co.il" in tmpl for tmpl in PACKSHOT_URL_TEMPLATES)
    assert PACKSHOT_USER_AGENT == f"supermarket-compare/{APP_VERSION} (+https://github.com/smoFF1/supermarket-compare)"
    assert Settings(_env_file=None).image_fetch_enabled is False

    monkeypatch.setattr(get_settings(), "image_fetch_enabled", True)

    valid_jpeg = JPEG_MAGIC + (b"\x00" * 600)
    fake_now = [100.0]
    sleeps: list[float] = []

    def _monotonic() -> float:
        return fake_now[0]

    def _sleep(sec: float) -> None:
        sleeps.append(sec)
        fake_now[0] += sec

    seen_requests: list[tuple[str, str]] = []

    def _handler(req: httpx.Request) -> httpx.Response:
        seen_requests.append((str(req.url), req.headers.get("user-agent", "")))
        if str(req.url).endswith("/robots.txt"):
            return httpx.Response(
                200,
                text="User-agent: *\nDisallow: /product/7290000060217/\nAllow: /\n",
            )
        if "7290000042442/medium.jpg" in str(req.url):
            return httpx.Response(200, headers={"Content-Type": "image/jpeg"}, content=valid_jpeg)
        if "7290000000000/medium.jpg" in str(req.url):
            return httpx.Response(429, text="Too Many Requests")
        return httpx.Response(404)

    with httpx.Client(
        headers={"User-Agent": PACKSHOT_USER_AGENT},
        transport=httpx.MockTransport(_handler),
        follow_redirects=False,
    ) as client:
        fetcher = PolitePackshotFetcher(
            client,
            min_interval_sec=1.01,
            monotonic_fn=_monotonic,
            sleep_fn=_sleep,
        )
        # 1. Allowed barcode -> fetches robots.txt once, throttles >=1s, downloads JPEG
        b1, m1 = fetcher.fetch_barcode_bytes("7290000042442")
        assert b1 == valid_jpeg and m1 is True

        # 2. Disallowed by robots.txt -> skipped without hitting /product/7290000060217/* and NOT marked checked
        b2, m2 = fetcher.fetch_barcode_bytes("7290000060217")
        assert b2 is None and m2 is False
        assert fetcher.skipped_robots == 2  # medium + large skipped

        # 3. 429 immediately stops the run -> subsequent barcode makes ZERO requests
        b3, m3 = fetcher.fetch_barcode_bytes("7290000000000")
        assert b3 is None and m3 is False
        assert fetcher.stopped_status == 429

        count_after_429 = len(seen_requests)
        b4, m4 = fetcher.fetch_barcode_bytes("7290000042459")
        assert b4 is None and m4 is False
        assert len(seen_requests) == count_after_429

    # Verify robots.txt was requested ONLY ONCE across the whole run, honest UA sent, and >=1s throttle enforced
    robots_calls = [u for u, _ in seen_requests if u.endswith("/robots.txt")]
    assert len(robots_calls) == 1
    assert all(ua == PACKSHOT_USER_AGENT for _, ua in seen_requests)
    assert not any("7290000060217" in u for u, _ in seen_requests)
    assert len(sleeps) >= 2 and all(s >= 1.0 for s in sleeps)


def test_m2_1_image_fetch_disabled_makes_zero_http_calls_across_api_worker_and_cli(
    isolated_test_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]  # noqa: F811
) -> None:
    dsn = isolated_test_db
    real_httpx_client = httpx.Client
    today_ymd = dt.datetime.now(ISRAEL_TZ).strftime("%Y%m%d")
    pf = tmp_path / f"PriceFull7290058140886-001-050-{today_ymd}-000500.xml"
    pf.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID>"
        "<Items>"
        "<Item><ItemCode>7290000042442</ItemCode><ItemName>חלב תנובה 3%</ItemName><bIsWeighted>0</bIsWeighted><ItemPrice>7.10</ItemPrice></Item>"
        "<Item><ItemCode>7290000060217</ItemCode><ItemName>פסטה אסם 500 גרם</ItemName><bIsWeighted>0</bIsWeighted><ItemPrice>5.90</ItemPrice></Item>"
        "</Items></Root>",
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
        assert ingest_price_full_file(conn, pf, cid).status == "SUCCESS"

    fake_raw = tmp_path / "raw_disabled"
    # Pre-seed ONLY 7290000042442 on local disk; 7290000060217 has no disk file and image_checked_at=NULL
    fake_jpeg = JPEG_MAGIC + (b"\x00" * 600)
    save_image_bytes_atomic(local_image_disk_path(fake_raw, "7290000042442"), fake_jpeg)

    monkeypatch.setattr(get_settings(), "raw_dir", fake_raw)
    monkeypatch.setattr(get_settings(), "database_url", _test_sqlalchemy_url())
    monkeypatch.setattr(get_settings(), "image_fetch_enabled", False)

    # Make real outbound httpx Client methods explode if any code path tries an outbound HTTP call
    def _forbid_outbound(*_args, **_kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("Outbound HTTP call attempted while IMAGE_FETCH_ENABLED is False!")

    monkeypatch.setattr(images_mod.httpx, "Client", _forbid_outbound)
    monkeypatch.setattr(images_mod.httpx, "get", _forbid_outbound)

    client = TestClient(app)

    # 1. Search & prices accurately report has_local_image (True for cached, False for uncached)
    r_search = client.get(
        "/api/v1/products/search?q=חלב&radius_km=5",
        headers={"X-User-Lat": "32.0158", "X-User-Lng": "34.7874"},
    )
    assert r_search.status_code == 200
    assert r_search.json()["products"][0]["has_local_image"] is True

    r_prices_miss = client.get("/api/v1/products/7290000060217/prices")
    assert r_prices_miss.status_code == 200
    assert r_prices_miss.json()["has_local_image"] is False
    assert r_prices_miss.json()["image_url"] is None

    # 2. GET /image serves cached file (200) and returns 404 on miss with ZERO outbound calls
    assert client.get("/api/v1/products/7290000042442/image").status_code == 200
    assert client.get("/api/v1/products/7290000060217/image").status_code == 404

    # 3. POST /products/images/resolve returns 200 with fetch_enabled=False and only local disk hits
    r_res = client.post(
        "/api/v1/products/images/resolve",
        json={"barcodes": ["7290000042442", "7290000060217"]},
    )
    assert r_res.status_code == 200
    assert r_res.json() == {
        "fetch_enabled": False,
        "images": {
            "7290000042442": "/api/v1/products/7290000042442/image",
            "7290000060217": None,
        },
    }

    # 4. Worker daily step makes zero outbound image calls when flag is False
    monkeypatch.setattr(
        "app.worker.run_daily_pipeline",
        lambda _chains: [{"chain_id": "7290058140886", "status": "SUCCESS"}],
    )
    monkeypatch.setattr("app.worker.evaluate_pipeline_health", lambda _o, required_chains=(): (True, 1.0))
    job_daily_prices_and_promos()

    # 5. CLI cache-images refuses to fetch when flag is False
    rc = etl_cli.main(["cache-images", "--limit", "5"])
    captured = capsys.readouterr().out
    assert rc == 1
    assert "IMAGE_FETCH_ENABLED is false" in captured

    # 6. Verify image_checked_at and image_url stayed NULL in DB for uncached product!
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT image_checked_at, image_url FROM products WHERE barcode = '7290000060217';")
            checked_at, img_url = cur.fetchone()
            assert checked_at is None
            assert img_url is None
        # Direct call to cache_product_images_to_disk also no-ops safely
        stats = cache_product_images_to_disk(conn, fake_raw, ["7290000060217"])
        assert stats["fetch_enabled"] is False
        assert stats["downloaded"] == 0

    # 7. Verify manual one-off CLI with IMAGE_FETCH_ENABLED=True + --barcodes-file + --limit
    bc_file = tmp_path / "barcodes.txt"
    bc_file.write_text("barcode\n7290000060217\n7290000042442\n", encoding="utf-8")
    monkeypatch.setattr(get_settings(), "image_fetch_enabled", True)

    def _mock_client_factory(**kwargs):  # noqa: ANN003
        def _cli_handler(req: httpx.Request) -> httpx.Response:
            if str(req.url).endswith("/robots.txt"):
                return httpx.Response(200, text="User-agent: *\nAllow: /\n")
            return httpx.Response(200, headers={"Content-Type": "image/jpeg"}, content=fake_jpeg)

        return real_httpx_client(
            headers=kwargs.get("headers"),
            transport=httpx.MockTransport(_cli_handler),
            follow_redirects=False,
        )

    monkeypatch.setattr(images_mod.httpx, "Client", _mock_client_factory)
    monkeypatch.setattr(images_mod, "MIN_HOST_INTERVAL_SEC", 0.0)
    rc_ok = etl_cli.main(["cache-images", "--barcodes-file", str(bc_file), "--limit", "1"])
    out_ok = capsys.readouterr().out
    assert rc_ok == 0
    assert "Saved 1 image files." in out_ok
    assert local_image_disk_path(fake_raw, "7290000060217").is_file()


def test_m2_1_freshness_least_seen_at_per_store_list_and_thursday_night_on_sunday(
    isolated_test_db: str, tmp_path: Path  # noqa: F811
) -> None:
    dsn = isolated_test_db
    # Thursday 2026-11-26 21:00 Asia/Jerusalem == 2026-11-26 19:00 UTC
    thu_pub_utc = dt.datetime(2026, 11, 26, 19, 0, 0, tzinfo=dt.timezone.utc)
    fri_ingest_utc = dt.datetime(2026, 11, 27, 8, 0, 0, tzinfo=dt.timezone.utc)

    pf_thu = tmp_path / "PriceFull7290058140886-001-050-20261126-210000.xml"
    pf_thu.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID>"
        "<Items><Item><ItemCode>7290000042442</ItemCode><ItemName>חלב תנובה 3%</ItemName>"
        "<bIsWeighted>0</bIsWeighted><ItemPrice>7.10</ItemPrice></Item></Items></Root>",
        encoding="utf-8",
    )

    # Unparseable filename timestamp -> must fall back to ingestion time
    pf_unparseable = tmp_path / "PriceFull_manual_snapshot_store718.xml"
    pf_unparseable.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>718</StoreID>"
        "<Items><Item><ItemCode>7290000042442</ItemCode><ItemName>חלב תנובה 3%</ItemName>"
        "<bIsWeighted>0</bIsWeighted><ItemPrice>7.20</ItemPrice></Item></Items></Root>",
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
        # Keep only the 2 Holon fixture stores tracked so per-store assertions are self-contained
        with conn.cursor() as cur:
            cur.execute("UPDATE chains SET is_active = FALSE WHERE chain_id <> %s;", (cid,))
        conn.commit()

        assert ingest_price_full_file(conn, pf_thu, cid, ingested_at=fri_ingest_utc).status == "SUCCESS"

        with conn.cursor() as cur:
            cur.execute(
                "SELECT sp.last_seen_at, s.last_file_published_at "
                "FROM store_prices sp JOIN stores s ON s.id = sp.store_id WHERE s.store_code = '50';"
            )
            seen_50, pub_50 = cur.fetchone()
            assert seen_50 == thu_pub_utc
            assert pub_50 == thu_pub_utc

    # Check on Sunday 2026-11-29 15:00 IL (13:00 UTC): 66h since Thu 21:00 IL <= 72h Shabbat recovery -> NOT stale!
    sunday_15_il_utc = dt.datetime(2026, 11, 29, 13, 0, 0, tzinfo=dt.timezone.utc)
    override_gen = app.dependency_overrides[get_db]()
    db_sess = next(override_gen)
    try:
        fresh_sun = compute_system_freshness(db_sess, now_utc=sunday_15_il_utc)
        assert fresh_sun.chains[0].threshold_hours == 72
        assert fresh_sun.stores_without_data == 1
        assert fresh_sun.chains[0].stores_without_data == 1
        assert fresh_sun.chains[0].fresh_stores_pct == 100.0
        assert fresh_sun.chains[0].is_stale is False
        by_sc_sun = {st.store_code: st for st in fresh_sun.stores}
        assert by_sc_sun["50"].last_file_published_at == thu_pub_utc
        assert by_sc_sun["50"].stale is False
        # Store 718 has no PriceFull yet -> counted in stores_without_data, not flagged stale
        assert by_sc_sun["718"].last_file_published_at is None
        assert by_sc_sun["718"].stale is False

        # Check on Monday 2026-11-30 10:00 IL (08:00 UTC): 85h > 48h weekday threshold -> STALE!
        monday_10_il_utc = dt.datetime(2026, 11, 30, 8, 0, 0, tzinfo=dt.timezone.utc)
        fresh_mon = compute_system_freshness(db_sess, now_utc=monday_10_il_utc)
        assert fresh_mon.chains[0].threshold_hours == 48
        by_sc_mon = {st.store_code: st for st in fresh_mon.stores}
        assert by_sc_mon["50"].stale is True
    finally:
        db_sess.close()

    # Now ingest unparseable filename on store 718 -> falls back to ingestion time
    fallback_ingest_utc = dt.datetime(2026, 11, 30, 9, 30, 0, tzinfo=dt.timezone.utc)
    with psycopg.connect(dsn) as conn:
        assert (
            ingest_price_full_file(conn, pf_unparseable, cid, ingested_at=fallback_ingest_utc).status
            == "SUCCESS"
        )
        with conn.cursor() as cur:
            cur.execute(
                "SELECT sp.last_seen_at, s.last_file_published_at "
                "FROM store_prices sp JOIN stores s ON s.id = sp.store_id WHERE s.store_code = '718';"
            )
            seen_718, pub_718 = cur.fetchone()
            assert seen_718 == fallback_ingest_utc
            assert pub_718 == fallback_ingest_utc


def test_m2_1_price_ratio_suspect_hides_unit_price_and_excludes_from_category_ranking(
    isolated_test_db: str, tmp_path: Path  # noqa: F811
) -> None:
    dsn = isolated_test_db
    real_httpx_client = httpx.Client
    today_ymd = dt.datetime.now(ISRAEL_TZ).strftime("%Y%m%d")

    coords_csv = tmp_path / "coords.csv"
    coords_csv.write_text(
        "chain_id,sub_chain_id,store_code,lat,lng,source,match_quality\n"
        "7290058140886,1,50,32.024538,34.798808,manual_osm,precise\n"
        "7290027600007,2,18,32.008140,34.791799,manual_osm,precise\n",
        encoding="utf-8",
    )
    shuf_stores = tmp_path / "Stores7290027600007-000-20261130-020000.xml"
    shuf_stores.write_text(
        "<Root><ChainID>7290027600007</ChainID><SubChains>"
        "<SubChain><SubChainID>2</SubChainID><SubChainName>שופרסל דיל</SubChainName><Stores>"
        "<Store><StoreID>18</StoreID><StoreName>דיל חולון</StoreName><Address>קרן היסוד 1</Address><City>6600</City></Store>"
        "</Stores></SubChain></SubChains></Root>",
        encoding="utf-8",
    )

    # Barcode 7290000042442: 6.00 vs 18.00 -> ratio = 3.00 > 2.5 -> price_ratio_suspect = True!
    # Barcode 7290000042459: 6.50 vs 7.20  -> ratio = 1.11 <= 2.5 -> price_ratio_suspect = False!
    rl_pf = tmp_path / f"PriceFull7290058140886-001-050-{today_ymd}-000500.xml"
    rl_pf.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID><Items>"
        "<Item><ItemCode>7290000042442</ItemCode><ItemName>משקה חשוד 1 ליטר</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>מיליליטר</UnitQty><Quantity>1000</Quantity><ItemPrice>6.00</ItemPrice></Item>"
        "<Item><ItemCode>7290000042459</ItemCode><ItemName>חלב רגיל 1 ליטר</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>מיליליטר</UnitQty><Quantity>1000</Quantity><ItemPrice>6.50</ItemPrice></Item>"
        "</Items></Root>",
        encoding="utf-8",
    )
    shuf_pf = tmp_path / f"PriceFull7290027600007-002-018-{today_ymd}-000500.xml"
    shuf_pf.write_text(
        "<Root><ChainID>7290027600007</ChainID><SubChainID>002</SubChainID><StoreID>018</StoreID><Items>"
        "<Item><ItemCode>7290000042442</ItemCode><ItemName>מארז שישיית בקבוקים מיוחדת</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>מיליליטר</UnitQty><Quantity>1000</Quantity><ItemPrice>18.00</ItemPrice></Item>"
        "<Item><ItemCode>7290000042459</ItemCode><ItemName>חלב רגיל 1 ליטר</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>מיליליטר</UnitQty><Quantity>1000</Quantity><ItemPrice>7.20</ItemPrice></Item>"
        "</Items></Root>",
        encoding="utf-8",
    )

    with psycopg.connect(dsn) as conn:
        ensure_active_v1_chains(conn)
        ingest_stores_file(
            conn,
            FIXTURES / "Stores7290058140886-000-20261127-050500.xml",
            "7290058140886",
            cbs_csv=DATA_DIR / "cbs_localities.csv",
            coordinates_csv=coords_csv,
        )
        ingest_stores_file(
            conn,
            shuf_stores,
            "7290027600007",
            cbs_csv=DATA_DIR / "cbs_localities.csv",
            coordinates_csv=coords_csv,
        )
        sync_store_coordinates(conn, coords_csv)

        # Verify Item 5: source=manual_osm & match_quality=precise loaded cleanly into `stores`
        with conn.cursor() as cur:
            cur.execute("SELECT coord_source, match_quality FROM stores WHERE chain_id = '7290058140886' AND store_code = '50';")
            assert cur.fetchone() == ("manual_osm", "precise")

        assert ingest_price_full_file(conn, rl_pf, "7290058140886").status == "SUCCESS"
        assert ingest_price_full_file(conn, shuf_pf, "7290027600007").status == "SUCCESS"

        # Seed category `dairy_milk` and assign both products as classified (`DONE`)
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO categories (slug, name_he, default_unit) VALUES ('dairy_milk', 'חלב טרי', 'ml');"
            )
            cur.execute(
                "UPDATE products SET category_slug = 'dairy_milk', classification_status = 'DONE' "
                "WHERE barcode IN ('7290000042442', '7290000042459');"
            )
        conn.commit()

    client = TestClient(app)

    # 1. Suspect barcode (ratio 3.0 > 2.5) flags price_ratio_suspect=True and hides price_per_100
    r_susp = client.get("/api/v1/products/7290000042442/prices")
    assert r_susp.status_code == 200
    body_susp = r_susp.json()
    assert body_susp["price_ratio_suspect"] is True
    assert body_susp["size_conflict"] is False
    assert all(p["price_per_100"] is None for p in body_susp["prices"])

    # 2. Normal barcode (ratio 1.11 <= 2.5) keeps price_ratio_suspect=False and exposes price_per_100
    r_norm = client.get("/api/v1/products/7290000042459/prices")
    assert r_norm.status_code == 200
    body_norm = r_norm.json()
    assert body_norm["price_ratio_suspect"] is False
    assert body_norm["prices"][0]["price_per_100"] == "0.65"

    # 3. CATEGORY ranking excludes price_ratio_suspect=True even though its raw price (6.00) is lower!
    override_gen = app.dependency_overrides[get_db]()
    db_sess = next(override_gen)
    try:
        cands = select_category_candidates(db_sess, "dairy_milk", "ml")
        assert {c["barcode"] for c in cands} == {"7290000042459"}
    finally:
        db_sess.close()
