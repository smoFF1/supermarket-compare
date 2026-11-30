from __future__ import annotations

import datetime as dt
from pathlib import Path

import psycopg
from fastapi.testclient import TestClient

from app.api.v1 import select_category_candidates
from app.db import get_db
from app.etl.loader import (
    ensure_active_v1_chains,
    ensure_chain,
    ingest_price_full_file,
    ingest_stores_file,
    sync_store_coordinates,
)
from app.etl.normalize import (
    ISRAEL_TZ,
    cross_chain_token_jaccard,
    is_suspect_price_mismatch,
    normalize_search_text,
    resolve_product_canonical,
    strip_promo_markers,
)
from app.main import app
from tests.test_etl_and_api_m1 import DATA_DIR, FIXTURES, isolated_test_db  # noqa: F401


def test_m2_2_never_synced_stores_excluded_from_freshness_pct_and_nearby(
    isolated_test_db: str, tmp_path: Path  # noqa: F811
) -> None:
    """Item 1: Tracked stores with last_file_published_at IS NULL must NOT lower fresh_stores_pct,
    must NOT make the chain stale, are reported in stores_without_data, and are excluded from /stores/nearby."""
    dsn = isolated_test_db
    today_ymd = dt.datetime.now(ISRAEL_TZ).strftime("%Y%m%d")

    pf_50 = tmp_path / f"PriceFull7290058140886-001-050-{today_ymd}-060000.xml"
    pf_50.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID>"
        "<Items><Item><ItemCode>7290000042442</ItemCode><ItemName>חלב תנובה 3% 1 ליטר</ItemName>"
        "<bIsWeighted>0</bIsWeighted><ItemPrice>7.10</ItemPrice></Item></Items></Root>",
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
        # Fixture tracks stores 50 and 718 in Holon; ingest PriceFull ONLY for store 50 (718 stays NULL like 737)
        assert ingest_price_full_file(conn, pf_50, cid).status == "SUCCESS"

    client = TestClient(app)

    r_fresh = client.get("/api/v1/system/freshness")
    assert r_fresh.status_code == 200
    f_body = r_fresh.json()
    assert f_body["total_tracked_stores"] == 2
    assert f_body["stores_without_data"] == 1

    rl = next(c for c in f_body["chains"] if c["chain_id"] == "7290058140886")
    assert rl["tracked_stores_count"] == 2
    assert rl["stores_without_data"] == 1
    assert rl["fresh_stores_count"] == 1
    assert rl["fresh_stores_pct"] == 100.0
    assert rl["is_stale"] is False

    by_sc = {s["store_code"]: s for s in f_body["stores"] if s["chain_id"] == "7290058140886"}
    assert by_sc["50"]["last_file_published_at"] is not None
    assert by_sc["50"]["stale"] is False
    assert by_sc["718"]["last_file_published_at"] is None
    assert by_sc["718"]["stale"] is False

    # /api/v1/stores/nearby must exclude never-synced store 718 so users never see empty branches
    r_nearby = client.get(
        "/api/v1/stores/nearby?radius_km=5",
        headers={"X-User-Lat": "32.0158", "X-User-Lng": "34.7874"},
    )
    assert r_nearby.status_code == 200
    assert [s["store_code"] for s in r_nearby.json()] == ["50"]


def test_m2_2_strip_promo_markers_unit_and_db_preservation(
    isolated_test_db: str, tmp_path: Path  # noqa: F811
) -> None:
    """Item 3: Strip leading/inline promo markers (*מבצע*, מבצע:, etc.) from products.display_name
    and search_text while preserving raw_name verbatim in product_name_observations."""
    assert strip_promo_markers('*מבצע* אורז יסמין 1 ק"ג') == 'אורז יסמין 1 ק"ג'
    assert strip_promo_markers("מבצע: קפה טורקי 200 גרם") == "קפה טורקי 200 גרם"
    assert strip_promo_markers("שוקולד חלב *מבצע* 100 גרם") == "שוקולד חלב 100 גרם"
    assert strip_promo_markers("חטיף בוטנים [מבצע] 80 גרם") == "חטיף בוטנים 80 גרם"
    assert "מבצע" not in normalize_search_text('*מבצע* אורז יסמין 1 ק"ג', "סוגת")

    canon = resolve_product_canonical(
        [
            {"chain_id": "7290803800003", "raw_name": "*מבצע* סירופ בטעם מייפל 500 גרם"},
            {"chain_id": "7290027600007", "raw_name": "סירופ בטעם מייפל 500 גרם"},
        ]
    )
    assert canon["display_name"] == "סירופ בטעם מייפל 500 גרם"

    dsn = isolated_test_db
    today_ymd = dt.datetime.now(ISRAEL_TZ).strftime("%Y%m%d")
    pf = tmp_path / f"PriceFull7290058140886-001-050-{today_ymd}-060000.xml"
    pf.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID><Items>"
        '<Item><ItemCode>7290000060217</ItemCode><ItemName>*מבצע* אורז יסמין 1 ק"ג</ItemName>'
        "<ManufacturerName>סוגת</ManufacturerName><bIsWeighted>0</bIsWeighted><ItemPrice>9.90</ItemPrice></Item>"
        "<Item><ItemCode>7290000066318</ItemCode><ItemName>מבצע: קפה טורקי *מבצע* 200 גרם</ItemName>"
        "<ManufacturerName>עלית</ManufacturerName><bIsWeighted>0</bIsWeighted><ItemPrice>14.90</ItemPrice></Item>"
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

        with conn.cursor() as cur:
            cur.execute(
                "SELECT p.barcode, p.display_name, p.search_text, o.raw_name "
                "FROM products p JOIN product_name_observations o ON o.barcode = p.barcode "
                "ORDER BY p.barcode ASC;"
            )
            rows = {bc: (dn, st, rn) for bc, dn, st, rn in cur.fetchall()}

    assert rows["7290000060217"] == (
        'אורז יסמין 1 ק"ג',
        "אורז יסמין 1 קג סוגת",
        '*מבצע* אורז יסמין 1 ק"ג',
    )
    assert rows["7290000066318"] == (
        "קפה טורקי 200 גרם",
        "קפה טורקי 200 גרם עלית",
        "מבצע: קפה טורקי *מבצע* 200 גרם",
    )


def test_m2_2_refined_price_ratio_suspect_collision_vs_listerine_vs_normal(
    isolated_test_db: str, tmp_path: Path  # noqa: F811
) -> None:
    """Item 4:
    - Delivery-fee vs drone collision (7290000000091, ratio > 2.5, internal 729000000xxxx + Jaccard 0.0):
      price_ratio_suspect=True, price_per_100 hidden, excluded from CATEGORY ranking.
    - Listerine case (7290008116565, ratio > 2.5, matching names with Jaccard >= 0.35):
      price_ratio_suspect=True (warning badge kept!), price_per_100 SHOWN, INCLUDED in CATEGORY ranking.
    - Normal ratio (<= 2.5): price_ratio_suspect=False even when names differ (no global Jaccard ban)."""
    listerine_names = [
        'מי פה ליסטרין פרש 500מ"ל',
        "מי פה בטעם מרענן פרש",
        'ליסטרין מי פה 500 מ"',
    ]
    assert cross_chain_token_jaccard(listerine_names) >= 0.35
    assert is_suspect_price_mismatch("7290008116565", listerine_names) is False

    collision_names = ["דמי משלוח - אתר אינט", "רחפן שלט עם מצלמה"]
    assert cross_chain_token_jaccard(collision_names) == 0.0
    assert is_suspect_price_mismatch("7290000000091", collision_names) is True
    assert is_suspect_price_mismatch("9770793914006", ["עיתון שישי א", "עיתון שישי ב"]) is True

    dsn = isolated_test_db
    today_ymd = dt.datetime.now(ISRAEL_TZ).strftime("%Y%m%d")

    coords_csv = tmp_path / "coords.csv"
    coords_csv.write_text(
        "chain_id,sub_chain_id,store_code,lat,lng,source,match_quality\n"
        "7290058140886,1,50,32.024538,34.798808,manual_osm,precise\n"
        "7290027600007,2,18,32.008140,34.791799,manual_osm,precise\n"
        "7290803800003,1,73,32.010035,34.809709,manual_osm,precise\n",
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
    yoh_stores = tmp_path / "Stores7290803800003-000-20261130-010000.xml"
    yoh_stores.write_text(
        "<Root><ChainID>7290803800003</ChainID><SubChains>"
        "<SubChain><SubChainID>1</SubChainID><SubChainName>יוחננוף</SubChainName><Stores>"
        "<Store><StoreID>73</StoreID><StoreName>יוחננוף חולון</StoreName><Address>המרכבה 5</Address><City>6600</City></Store>"
        "</Stores></SubChain></SubChains></Root>",
        encoding="utf-8",
    )

    rl_pf = tmp_path / f"PriceFull7290058140886-001-050-{today_ymd}-060000.xml"
    rl_pf.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID><Items>"
        "<Item><ItemCode>7290000000091</ItemCode><ItemName>דמי משלוח - אתר אינט</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>מיליליטר</UnitQty><Quantity>500</Quantity><ItemPrice>29.90</ItemPrice></Item>"
        "<Item><ItemCode>7290008116565</ItemCode><ItemName>מי פה בטעם מרענן פרש</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>מיליליטר</UnitQty><Quantity>500</Quantity><ItemPrice>11.90</ItemPrice></Item>"
        "<Item><ItemCode>7290000042459</ItemCode><ItemName>שטיפת פה מנטה עדינה</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>מיליליטר</UnitQty><Quantity>500</Quantity><ItemPrice>14.90</ItemPrice></Item>"
        "</Items></Root>",
        encoding="utf-8",
    )
    shuf_pf = tmp_path / f"PriceFull7290027600007-002-018-{today_ymd}-060000.xml"
    shuf_pf.write_text(
        "<Root><ChainID>7290027600007</ChainID><SubChainID>002</SubChainID><StoreID>018</StoreID><Items>"
        '<Item><ItemCode>7290008116565</ItemCode><ItemName>מי פה ליסטרין פרש 500מ"ל</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>מיליליטר</UnitQty><Quantity>500</Quantity><ItemPrice>29.90</ItemPrice></Item>'
        "<Item><ItemCode>7290000042459</ItemCode><ItemName>נוזל דנטלי מרענן יומי</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>מיליליטר</UnitQty><Quantity>500</Quantity><ItemPrice>18.90</ItemPrice></Item>"
        "</Items></Root>",
        encoding="utf-8",
    )
    yoh_pf = tmp_path / f"PriceFull7290803800003-001-073-{today_ymd}-060000.xml"
    yoh_pf.write_text(
        "<Root><ChainID>7290803800003</ChainID><SubChainID>001</SubChainID><StoreID>073</StoreID><Items>"
        "<Item><ItemCode>7290000000091</ItemCode><ItemName>רחפן שלט עם מצלמה</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>מיליליטר</UnitQty><Quantity>500</Quantity><ItemPrice>149.90</ItemPrice></Item>"
        '<Item><ItemCode>7290008116565</ItemCode><ItemName>ליסטרין מי פה 500 מ"</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>מיליליטר</UnitQty><Quantity>500</Quantity><ItemPrice>21.90</ItemPrice></Item>'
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
        ingest_stores_file(conn, shuf_stores, "7290027600007", cbs_csv=DATA_DIR / "cbs_localities.csv", coordinates_csv=coords_csv)
        ingest_stores_file(conn, yoh_stores, "7290803800003", cbs_csv=DATA_DIR / "cbs_localities.csv", coordinates_csv=coords_csv)
        sync_store_coordinates(conn, coords_csv)

        assert ingest_price_full_file(conn, rl_pf, "7290058140886").status == "SUCCESS"
        assert ingest_price_full_file(conn, shuf_pf, "7290027600007").status == "SUCCESS"
        assert ingest_price_full_file(conn, yoh_pf, "7290803800003").status == "SUCCESS"

        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO categories (slug, name_he, default_unit) VALUES ('pharma_mouthwash', 'מי פה', 'ml');"
            )
            cur.execute(
                "UPDATE products SET category_slug = 'pharma_mouthwash', classification_status = 'DONE' "
                "WHERE barcode IN ('7290000000091', '7290008116565', '7290000042459');"
            )
        conn.commit()

    client = TestClient(app)

    # 1. Delivery-fee / drone collision: flagged suspect AND unit price hidden
    r_col = client.get("/api/v1/products/7290000000091/prices")
    assert r_col.status_code == 200
    b_col = r_col.json()
    assert b_col["price_ratio_suspect"] is True
    assert all(p["price_per_100"] is None and p["price_per_unit"] is None for p in b_col["prices"])

    # 2. Listerine: flagged suspect (warning badge kept!) AND price_per_100 is NOT hidden!
    r_lis = client.get("/api/v1/products/7290008116565/prices")
    assert r_lis.status_code == 200
    b_lis = r_lis.json()
    assert b_lis["price_ratio_suspect"] is True
    lis_by_chain = {p["chain_id"]: p["price_per_100"] for p in b_lis["prices"]}
    assert lis_by_chain == {
        "7290058140886": "2.38",
        "7290803800003": "4.38",
        "7290027600007": "5.98",
    }

    # 3. Normal price ratio (18.90 / 14.90 = 1.27 <= 2.5): NOT flagged suspect even with zero token overlap
    r_norm = client.get("/api/v1/products/7290000042459/prices")
    assert r_norm.status_code == 200
    b_norm = r_norm.json()
    assert b_norm["price_ratio_suspect"] is False
    assert [p["price_per_100"] for p in b_norm["prices"]] == ["2.98", "3.78"]

    # 4. CATEGORY ranking excludes the collision (7290000000091) while keeping BOTH Listerine and normal product!
    override_gen = app.dependency_overrides[get_db]()
    db_sess = next(override_gen)
    try:
        cands = select_category_candidates(db_sess, "pharma_mouthwash", "ml")
        cand_bcs = {c["barcode"] for c in cands}
        assert cand_bcs == {"7290008116565", "7290000042459"}
        assert cands[0]["barcode"] == "7290008116565"  # 2.38 per 100ml wins cleanly
    finally:
        db_sess.close()
