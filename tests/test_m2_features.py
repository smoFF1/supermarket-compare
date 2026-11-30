from __future__ import annotations

import datetime as dt
from pathlib import Path

import psycopg
from fastapi.testclient import TestClient

from app.api.v1 import _freshness_threshold_hours, _is_chain_stale
from app.etl.loader import (
    ensure_active_v1_chains,
    ensure_chain,
    ingest_price_full_file,
    ingest_promo_full_file,
    ingest_stores_file,
    sync_store_coordinates,
)
from app.etl.normalize import ISRAEL_TZ
from app.etl.parser import parse_price_full_xml, parse_stores_xml
from app.main import app
from app.worker import create_scheduler
from tests.test_etl_and_api_m1 import DATA_DIR, FIXTURES, isolated_test_db  # noqa: F401


def test_m2_freshness_thresholds_weekday_shabbat_and_holidays() -> None:
    # Wednesday 12:00 UTC -> weekday 48h threshold
    wed_utc = dt.datetime(2026, 11, 25, 12, 0, tzinfo=dt.timezone.utc)
    assert _freshness_threshold_hours(wed_utc) == 48.0
    assert not _is_chain_stale(wed_utc - dt.timedelta(hours=47), wed_utc)
    assert _is_chain_stale(wed_utc - dt.timedelta(hours=49), wed_utc)

    # Saturday 12:00 UTC -> Shabbat 72h threshold
    sat_utc = dt.datetime(2026, 11, 28, 12, 0, tzinfo=dt.timezone.utc)
    assert _freshness_threshold_hours(sat_utc) == 72.0
    assert not _is_chain_stale(sat_utc - dt.timedelta(hours=60), sat_utc)
    assert _is_chain_stale(sat_utc - dt.timedelta(hours=73), sat_utc)

    # Sunday 08:00 UTC -> post-Shabbat recovery window 72h threshold
    sun_utc = dt.datetime(2026, 11, 29, 8, 0, tzinfo=dt.timezone.utc)
    assert _freshness_threshold_hours(sun_utc) == 72.0

    # Yom Kippur 2026 (2026-09-21, Monday) -> Israeli public holiday 72h threshold
    yk_utc = dt.datetime(2026, 9, 21, 10, 0, tzinfo=dt.timezone.utc)
    assert _freshness_threshold_hours(yk_utc) == 72.0


def test_m2_worker_schedules_weekly_stores_and_daily_run() -> None:
    sched = create_scheduler()
    job_ids = {j.id for j in sched.get_jobs()}
    assert job_ids == {"weekly_stores_sync", "daily_price_and_promo_sync"}


def test_m2_per_reason_rejection_counts_and_subchain_names(tmp_path: Path) -> None:
    xml_path = tmp_path / "PriceFull7290058140886-001-050-20261130-100000.xml"
    xml_path.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID>"
        "<Items>"
        "<Item><ItemCode>7290000042442</ItemCode><ItemName>חלב 3%</ItemName><bIsWeighted>0</bIsWeighted><ItemPrice>7.10</ItemPrice></Item>"
        "<Item><ItemCode>109</ItemCode><ItemName>עגבנייה במשקל</ItemName><bIsWeighted>1</bIsWeighted><ItemPrice>6.90</ItemPrice></Item>"
        "<Item><ItemCode>4455</ItemCode><ItemName>קוד פנימי קצר</ItemName><bIsWeighted>0</bIsWeighted><ItemPrice>9.90</ItemPrice></Item>"
        "<Item><ItemCode>11182700959</ItemCode><ItemName>ספרת ביקורת שגויה</ItemName><bIsWeighted>0</bIsWeighted><ItemPrice>12.00</ItemPrice></Item>"
        "<Item><ItemCode>7290000066318</ItemCode><ItemName>מחיר אפס</ItemName><bIsWeighted>0</bIsWeighted><ItemPrice>0.00</ItemPrice></Item>"
        "</Items></Root>",
        encoding="utf-8",
    )
    parsed = parse_price_full_xml(xml_path)
    assert parsed.rows_read == 5
    assert parsed.rows_loaded == 1
    assert parsed.rows_rejected == 4
    assert parsed.rejected_weighted_count == 1
    assert parsed.rejected_short_code_count == 1
    assert parsed.rejected_invalid_check_digit_count == 1
    assert parsed.rejected_nonpositive_price_count == 1

    sh_stores = parse_stores_xml(FIXTURES / "Stores7290027600007-000-20261127-020.xml")
    assert all(s.sub_chain_name for s in sh_stores)


def test_m2_promofull_badges_subchain_fallback_and_stale_api(
    isolated_test_db: str, tmp_path: Path  # noqa: F811
) -> None:
    dsn = isolated_test_db
    coords_csv = tmp_path / "coords.csv"
    coords_csv.write_text(
        "chain_id,sub_chain_id,store_code,lat,lng,source,match_quality\n"
        "7290058140886,1,50,32.024538,34.798808,osm,needs_manual_check\n"
        "7290803800003,1,73,32.010035,34.809709,osm,needs_manual_check\n"
        "7290027600007,8,124,32.012373,34.748748,osm,needs_manual_check\n",
        encoding="utf-8",
    )

    yoh_stores = tmp_path / "Stores7290803800003-000-20261130-010000.xml"
    yoh_stores.write_text(
        "<Root><ChainID>7290803800003</ChainID><ChainName>יוחננוף</ChainName>"
        "<SubChains><SubChain><SubChainID>001</SubChainID><SubChainName>1</SubChainName>"
        "<Stores><Store><StoreID>073</StoreID><StoreName>חולון המרכבה</StoreName>"
        "<Address>unknown</Address><City>0</City><ZIPCode>0000000</ZIPCode></Store></Stores>"
        "</SubChain></SubChains></Root>",
        encoding="utf-8",
    )

    shuf_stores = tmp_path / "Stores7290027600007-000-20261130-020000.xml"
    shuf_stores.write_text(
        "<Chain><ChainId>7290027600007</ChainId><ChainName>שופרסל</ChainName>"
        "<SubChains><SubChain><SubChainId>8</SubChainId><SubChainName>יוניברס</SubChainName>"
        "<Stores><Store><StoreId>124</StoreId><StoreName>יוניברס בת ים</StoreName>"
        "<Address>אורט ישראל 25</Address><City>6200</City><ZipCode>59590</ZipCode></Store></Stores>"
        "</SubChain></SubChains></Chain>",
        encoding="utf-8",
    )

    today_ymd = dt.datetime.now(ISRAEL_TZ).strftime("%Y%m%d")

    # Yohananof PriceFull uses SubChainID=000 while Stores XML used 001 -> fallback resolves store 73!
    yoh_pf = tmp_path / f"PriceFull7290803800003-000-073-{today_ymd}-000500.xml"
    yoh_pf.write_text(
        "<Root><ChainID>7290803800003</ChainID><SubChainID>000</SubChainID><StoreID>073</StoreID>"
        "<Items><Item><PriceUpdateTime>2026-11-30T04:00:00</PriceUpdateTime>"
        "<ItemCode>7290000042442</ItemCode><ItemName>חלב תנובה 3% 1 ליטר</ItemName>"
        "<bIsWeighted>0</bIsWeighted><UnitQty>ליטר</UnitQty><Quantity>1.00</Quantity>"
        "<ItemPrice>6.80</ItemPrice></Item></Items></Root>",
        encoding="utf-8",
    )

    # Shufersal Universe PriceFull uses SubChainID=002 while Stores XML used 8 -> fallback resolves store 124!
    shuf_pf = tmp_path / f"PriceFull7290027600007-002-124-{today_ymd}-000500.xml"
    shuf_pf.write_text(
        "<Root><ChainID>7290027600007</ChainID><SubChainID>002</SubChainID><StoreID>124</StoreID>"
        "<Items><Item><PriceUpdateTime>2026-11-30T04:00:00</PriceUpdateTime>"
        "<ItemCode>7290000042442</ItemCode><ItemName>חלב תנובה טרי 3% קרטון 1 ליטר</ItemName>"
        "<bIsWeighted>0</bIsWeighted><UnitQty>מיליליטר</UnitQty><Quantity>1000</Quantity>"
        "<ItemPrice>6.90</ItemPrice></Item></Items></Root>",
        encoding="utf-8",
    )

    # PromoFull with BOTH ClubID 0 ("יש מבצע בסניף") on Yohananof and Club-only ("מבצע מועדון") on Shufersal
    yoh_promo = tmp_path / "PromoFull7290803800003-000-073-20261130-040000.xml"
    yoh_promo.write_text(
        "<Root><ChainID>7290803800003</ChainID><SubChainID>000</SubChainID><StoreID>073</StoreID>"
        "<Promotions><Promotion><PromotionID>1001</PromotionID>"
        "<PromotionDescription>2 ב-12 ש\"ח</PromotionDescription>"
        "<PromotionEndDateTime>2027-12-31T23:59:00</PromotionEndDateTime>"
        "<ClubID>0 - כלל הלקוחות</ClubID>"
        "<Groups><Group><PromotionItems><PromotionItem>"
        "<ItemCode>7290000042442</ItemCode><bIsWeighted>0</bIsWeighted>"
        "</PromotionItem></PromotionItems></Group></Groups>"
        "</Promotion></Promotions></Root>",
        encoding="utf-8",
    )

    shuf_promo = tmp_path / "PromoFull7290027600007-002-124-20261130-040000.xml"
    shuf_promo.write_text(
        "<Root><ChainId>7290027600007</ChainId><SubChainId>002</SubChainId><StoreId>124</StoreId>"
        "<Promotions><Promotion><PromotionId>2002</PromotionId>"
        "<PromotionDescription>מועדון אשראי</PromotionDescription>"
        "<PromotionEndDate>2027-12-31</PromotionEndDate><PromotionEndHour>23:59:00</PromotionEndHour>"
        "<Clubs><ClubId>2 - מועדון אשראי</ClubId></Clubs>"
        "<PromotionItems><Item><ItemCode>7290000042442</ItemCode><bIsWeighted>0</bIsWeighted></Item></PromotionItems>"
        "</Promotion></Promotions></Root>",
        encoding="utf-8",
    )

    with psycopg.connect(dsn) as conn:
        ensure_active_v1_chains(conn)
        rl_cid = ensure_chain(conn, "RAMI_LEVY")
        ingest_stores_file(
            conn,
            FIXTURES / "Stores7290058140886-000-20261127-050500.xml",
            rl_cid,
            cbs_csv=DATA_DIR / "cbs_localities.csv",
            coordinates_csv=coords_csv,
        )
        ingest_stores_file(conn, yoh_stores, "7290803800003", cbs_csv=DATA_DIR / "cbs_localities.csv", coordinates_csv=coords_csv)
        ingest_stores_file(conn, shuf_stores, "7290027600007", cbs_csv=DATA_DIR / "cbs_localities.csv", coordinates_csv=coords_csv)
        sync_store_coordinates(conn, coords_csv)

        assert ingest_price_full_file(conn, yoh_pf, "7290803800003").status == "SUCCESS"
        assert ingest_price_full_file(conn, shuf_pf, "7290027600007").status == "SUCCESS"
        assert ingest_promo_full_file(conn, yoh_promo, "7290803800003").status == "SUCCESS"
        assert ingest_promo_full_file(conn, shuf_promo, "7290027600007").status == "SUCCESS"

        # Second PromoFull run is idempotent
        assert ingest_promo_full_file(conn, yoh_promo, "7290803800003").status == "SKIPPED_DUPLICATE"

        # Backdate Rami Levy processed_at by 96h to verify stale-chain detection in API
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE ingestion_files SET processed_at = NOW() - INTERVAL '96 hours' WHERE chain_id = %s;",
                (rl_cid,),
            )
        conn.commit()

    client = TestClient(app)
    r_prices = client.get("/api/v1/products/7290000042442/prices?lat=32.0158&lng=34.7874&radius_km=10")
    assert r_prices.status_code == 200
    offers = {o["chain_id"]: o for o in r_prices.json()["prices"]}
    assert offers["7290803800003"]["has_promo"] is True
    assert offers["7290803800003"]["has_club_promo"] is False
    assert offers["7290803800003"]["price"] == "6.80"
    assert len(offers["7290803800003"]["promotions"]) == 1
    assert offers["7290803800003"]["promotions"][0]["is_club_only"] is False

    assert offers["7290027600007"]["has_promo"] is False
    assert offers["7290027600007"]["has_club_promo"] is True
    assert offers["7290027600007"]["sub_chain_name"] == "יוניברס"
    assert offers["7290027600007"]["price"] == "6.90"  # Club promo never folded into price
    assert len(offers["7290027600007"]["promotions"]) == 1
    assert offers["7290027600007"]["promotions"][0]["is_club_only"] is True

    r_fresh = client.get("/api/v1/system/freshness")
    assert r_fresh.status_code == 200
    f_by_cid = {c["chain_id"]: c for c in r_fresh.json()["chains"]}
    assert f_by_cid["7290058140886"]["is_stale"] is True
    assert f_by_cid["7290803800003"]["is_stale"] is False
    assert f_by_cid["7290027600007"]["is_stale"] is False


def test_product_image_local_disk_cache_and_lazy_fetch(
    isolated_test_db: str, tmp_path: Path, monkeypatch  # noqa: F811, ANN001
) -> None:
    from app.config import get_settings
    from app.etl.images import JPEG_MAGIC, local_image_disk_path

    dsn = isolated_test_db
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

    # Point settings.raw_dir to isolated tmp_path and explicitly opt into IMAGE_FETCH_ENABLED=True for fetch test
    fake_raw_dir = tmp_path / "raw_test"
    monkeypatch.setattr(get_settings(), "raw_dir", fake_raw_dir)
    monkeypatch.setattr(get_settings(), "image_fetch_enabled", True)

    fake_jpeg = JPEG_MAGIC + (b"\x00" * 600)
    external_calls: list[str] = []

    def _fake_download(_client, bc: str, fetcher=None) -> tuple[bytes | None, bool]:  # noqa: ANN001, ARG001
        external_calls.append(bc)
        if bc == "7290000042442":
            return fake_jpeg, True
        return None, True  # Definitively missing -> cached as NULL

    monkeypatch.setattr("app.etl.images.download_packshot_bytes", _fake_download)

    client = TestClient(app)

    # 1. First GET /products/7290000042442/image downloads once, saves to local disk, and serves JPEG
    r_img1 = client.get("/api/v1/products/7290000042442/image")
    assert r_img1.status_code == 200
    assert r_img1.headers["content-type"] == "image/jpeg"
    assert r_img1.content == fake_jpeg
    assert external_calls == ["7290000042442"]
    saved_file = local_image_disk_path(fake_raw_dir, "7290000042442")
    assert saved_file.is_file()

    # 2. Second GET serves directly from local disk -> ZERO external calls!
    external_calls.clear()
    r_img2 = client.get("/api/v1/products/7290000042442/image")
    assert r_img2.status_code == 200
    assert r_img2.content == fake_jpeg
    assert external_calls == []

    # 3. Missing image returns 404 once, records negative cache in DB, and 2nd request makes 0 external calls
    r_miss1 = client.get("/api/v1/products/7290000060217/image")
    assert r_miss1.status_code == 404
    assert external_calls == ["7290000060217"]

    external_calls.clear()
    r_miss2 = client.get("/api/v1/products/7290000060217/image")
    assert r_miss2.status_code == 404
    assert external_calls == []

    # 4. Search endpoint exposes local image_url and image_checked=True
    r_search = client.get("/api/v1/products/search?q=חלב&lat=32.0158&lng=34.7874&radius_km=5")
    assert r_search.status_code == 200
    milk = next(p for p in r_search.json()["products"] if p["barcode"] == "7290000042442")
    assert milk["image_checked"] is True
    assert milk["image_url"] == "/api/v1/products/7290000042442/image"
