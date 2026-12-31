from __future__ import annotations

import os
import re
from collections.abc import Generator
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.config import PROJECT_ROOT, get_settings
from app.db import get_db
from app.etl.loader import ensure_chain, ingest_price_full_file, ingest_stores_file
from app.main import app

FIXTURES = Path(__file__).resolve().parent / "fixtures"
DATA_DIR = PROJECT_ROOT / "data"
TEST_DB_NAME = os.environ.get("SUPERMARKET_TEST_DB", f"supermarket_test_{os.getpid()}")


def _assert_safe_test_db_name(db_name: str, active_db_name: str | None) -> None:
    if not re.fullmatch(r"[a-zA-Z0-9_]+", db_name):
        raise ValueError(f"Unsafe test database identifier: {db_name!r}")
    if "test" not in db_name.lower() or db_name in {"postgres", "supermarket", active_db_name or ""}:
        raise ValueError(
            f"Refusing to create/drop database {db_name!r} (must contain 'test' and differ from active DB)"
        )


def _admin_dsn() -> str:
    url = make_url(get_settings().psycopg_dsn).set(database="postgres")
    return url.render_as_string(hide_password=False)


def _test_sqlalchemy_url() -> str:
    base_url = make_url(get_settings().database_url)
    _assert_safe_test_db_name(TEST_DB_NAME, base_url.database)
    return base_url.set(database=TEST_DB_NAME).render_as_string(hide_password=False)


def _test_psycopg_dsn() -> str:
    base_url = make_url(get_settings().psycopg_dsn)
    _assert_safe_test_db_name(TEST_DB_NAME, base_url.database)
    return base_url.set(database=TEST_DB_NAME).render_as_string(hide_password=False)


def _db_reachable() -> bool:
    try:
        with psycopg.connect(_admin_dsn(), connect_timeout=2) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                return cur.fetchone() is not None
    except psycopg.OperationalError as exc:
        msg = str(exc).lower()
        unreachable_markers = (
            "connection refused",
            "could not connect",
            "network is unreachable",
            "name or service not known",
            "temporary failure in name resolution",
            "timeout expired",
            "operation not permitted",
        )
        if any(m in msg for m in unreachable_markers):
            return False
        raise


@pytest.fixture()
def isolated_test_db() -> Generator[str, None, None]:
    if not _db_reachable():
        pytest.skip("PostgreSQL container not reachable")

    active_db = make_url(get_settings().database_url).database
    _assert_safe_test_db_name(TEST_DB_NAME, active_db)

    with psycopg.connect(_admin_dsn(), autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid();",
                (TEST_DB_NAME,),
            )
            cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB_NAME};")
            cur.execute(f"CREATE DATABASE {TEST_DB_NAME};")

    engine = create_engine(_test_sqlalchemy_url(), pool_pre_ping=True)
    # Run migration SQL directly through Alembic Operations on isolated test DB
    with engine.begin() as connection:
        from alembic.runtime.migration import MigrationContext
        from alembic.operations import Operations
        import importlib.util

        mc = MigrationContext.configure(connection)
        for mod_name, rel_file in (
            ("m0001", "0001_initial_schema.py"),
            ("m0002", "0002_m2_stores_and_rejections.py"),
            ("m0003", "0003_product_images.py"),
            ("m0004", "0004_review_hardening.py"),
            ("m0005", "0005_m2_1_cleanup.py"),
            ("m0006", "0006_m2_2_cleanup.py"),
            ("m0007", "0007_m3_classification.py"),
        ):
            spec = importlib.util.spec_from_file_location(
                mod_name, PROJECT_ROOT / "alembic" / "versions" / rel_file
            )
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            with Operations.context(mc):
                mod.upgrade()

    TestSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def _override_get_db():
        db = TestSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        yield _test_psycopg_dsn()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        with psycopg.connect(_admin_dsn(), autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid();",
                    (TEST_DB_NAME,),
                )
                cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB_NAME};")


def test_m1_idempotent_ingestion_price_history_and_api_search(
    isolated_test_db: str, tmp_path: Path
) -> None:
    dsn = isolated_test_db
    with psycopg.connect(dsn) as conn:
        chain_id = ensure_chain(conn, "RAMI_LEVY")

        # 1. Ingest trimmed real Stores fixture + Holon coordinates
        s_out1 = ingest_stores_file(
            conn,
            FIXTURES / "Stores7290058140886-000-20261127-050500.xml",
            chain_id,
            cbs_csv=DATA_DIR / "cbs_localities.csv",
            coordinates_csv=DATA_DIR / "store_coordinates.csv",
        )
        assert s_out1.status == "SUCCESS"
        assert s_out1.rows_loaded == 4

        # 2. Ingest trimmed real PriceFull fixture for tracked Holon store 050
        pf_path = FIXTURES / "PriceFull7290058140886-001-050-20261127-120007.xml"
        p_out1 = ingest_price_full_file(conn, pf_path, chain_id)
        assert p_out1.status == "SUCCESS"
        assert p_out1.rows_loaded >= 10
        assert p_out1.invalid_ean13_check_count >= 1

        # Also ingest store 718 cp1255 fixture so both Holon stores have prices
        pf_718 = FIXTURES / "PriceFull7290058140886-001-718-20261127-120005.xml"
        p_718_out = ingest_price_full_file(conn, pf_718, chain_id)
        assert p_718_out.status == "SUCCESS"
        assert p_718_out.rows_loaded == 1

        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM ingestion_files;")
            cnt_ing = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM stores;")
            cnt_stores = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM stores WHERE is_tracked = TRUE;")
            cnt_tracked = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM products;")
            cnt_prod = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM product_name_observations;")
            cnt_obs = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM store_prices;")
            cnt_sp = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM price_history;")
            cnt_ph = cur.fetchone()[0]

        assert cnt_ing == 3
        assert cnt_tracked == 2
        assert cnt_ph == 0

        # 3. Re-run identical ingestion -> MUST skip and create ZERO duplicates
        assert (
            ingest_stores_file(
                conn,
                FIXTURES / "Stores7290058140886-000-20261127-050500.xml",
                chain_id,
                cbs_csv=DATA_DIR / "cbs_localities.csv",
                coordinates_csv=DATA_DIR / "store_coordinates.csv",
            ).status
            == "SKIPPED_DUPLICATE"
        )
        assert ingest_price_full_file(conn, pf_path, chain_id).status == "SKIPPED_DUPLICATE"
        assert ingest_price_full_file(conn, pf_718, chain_id).status == "SKIPPED_DUPLICATE"

        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM ingestion_files;")
            assert cur.fetchone()[0] == cnt_ing
            cur.execute("SELECT COUNT(*) FROM stores;")
            assert cur.fetchone()[0] == cnt_stores
            cur.execute("SELECT COUNT(*) FROM products;")
            assert cur.fetchone()[0] == cnt_prod
            cur.execute("SELECT COUNT(*) FROM product_name_observations;")
            assert cur.fetchone()[0] == cnt_obs
            cur.execute("SELECT COUNT(*) FROM store_prices;")
            assert cur.fetchone()[0] == cnt_sp
            cur.execute("SELECT COUNT(*) FROM price_history;")
            assert cur.fetchone()[0] == cnt_ph

        # 4. Newer PriceFull with a changed price logs exactly 1 row in price_history
        import datetime as dt

        today_ymd = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
        updated_718 = tmp_path / f"PriceFull7290058140886-001-718-{today_ymd}-010005.xml"
        updated_718.write_text(
            "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>718</StoreID>"
            "<Items><Item><PriceUpdateTime>2026-11-28T09:00:00</PriceUpdateTime>"
            "<ItemCode>7290000042442</ItemCode><ItemName>חלב תנובה 3% קרטון 1 ליטר</ItemName>"
            "<bIsWeighted>0</bIsWeighted><UnitQty>ליטר</UnitQty><Quantity>1.00</Quantity>"
            "<ItemPrice>7.50</ItemPrice></Item></Items></Root>",
            encoding="utf-8",
        )
        upd_out = ingest_price_full_file(conn, updated_718, chain_id)
        assert upd_out.status == "SUCCESS"
        assert upd_out.price_changes_logged == 1

        # 5. Untracked store file is skipped
        untracked_xml = tmp_path / "PriceFull7290058140886-001-001-20261127-120000.xml"
        untracked_xml.write_text(
            "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>001</StoreID>"
            "<Items><Item><ItemCode>7290000042442</ItemCode><ItemName>חלב</ItemName>"
            "<bIsWeighted>0</bIsWeighted><ItemPrice>6.90</ItemPrice></Item></Items></Root>",
            encoding="utf-8",
        )
        assert ingest_price_full_file(conn, untracked_xml, chain_id).status == "SKIPPED_UNTRACKED_STORE"

    # 6. Verify REST API endpoints
    client = TestClient(app)
    r_stores = client.get("/api/v1/stores/nearby?lat=32.0158&lng=34.7874&radius_km=5")
    assert r_stores.status_code == 200
    assert {s["store_code"] for s in r_stores.json()} == {"50", "718"}

    # Location outside Holon (e.g. Haifa) works cleanly and returns 0 nearby stores
    r_haifa = client.get("/api/v1/stores/nearby?lat=32.7940&lng=34.9896&radius_km=5")
    assert r_haifa.status_code == 200
    assert r_haifa.json() == []

    r_search = client.get(
        "/api/v1/products/search", params={"q": "חלב", "lat": 32.0158, "lng": 34.7874, "radius_km": 5}
    )
    assert r_search.status_code == 200
    products = r_search.json()["products"]
    assert len(products) >= 1
    assert any(len(p["store_prices"]) >= 1 for p in products)

    r_prices = client.get("/api/v1/products/7290000042442/prices?lat=32.0158&lng=34.7874&radius_km=5")
    assert r_prices.status_code == 200
    assert r_prices.json()["prices"][0]["price"] == "7.50"

    r_fresh = client.get("/api/v1/system/freshness")
    assert r_fresh.status_code == 200
    assert r_fresh.json()["total_tracked_stores"] == 2
