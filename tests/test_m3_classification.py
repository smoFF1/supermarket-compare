"""Comprehensive Milestone M3 unit & integration tests (strictly mocked LLM — zero live API calls)."""
from __future__ import annotations

import csv
import datetime as dt
import itertools
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api.v1 import select_category_candidates
from app.config import PROJECT_ROOT, Settings
from app.db import get_db
from app.etl.classifier import (
    ALLOWED_ATTRIBUTE_KEYS,
    build_openai_compatible_caller,
    classify_deterministic_products,
    classify_pending_products,
    extract_deterministic_brand,
    extract_explicit_attributes,
    match_deterministic_category,
    sanitize_explicit_attributes,
)
from app.etl.loader import (
    ensure_active_v1_chains,
    ensure_chain,
    ingest_price_full_file,
    ingest_stores_file,
    load_categories_csv,
    recompute_all_product_sizes,
    seed_categories_from_csv,
    sync_store_coordinates,
)
from app.etl.normalize import ISRAEL_TZ, resolve_product_canonical
from app.etl.review import (
    detect_price_outliers,
    export_needs_review_csv,
    import_manual_review_csv,
)
from app.etl.size_parser import extract_package_size
from app.main import app
from scripts.evaluate_m3 import evaluate_against_db, generate_stratified_eval_template
from tests.test_etl_and_api_m1 import DATA_DIR, FIXTURES, isolated_test_db  # noqa: F401


def test_m3_size_parser_edge_cases_and_cross_chain_conflicts() -> None:
    # 1. UnitQty='לא ידוע' or empty falls back to UnitOfMeasure
    s_unknown = extract_package_size("0.75", "לא ידוע", "ליטר", "שמן זית כתית")
    assert (s_unknown.normalized_amount, s_unknown.normalized_unit, s_unknown.pack_count, s_unknown.size_source) == (
        Decimal("750.00"),
        "ml",
        1,
        "XML_FIELDS",
    )
    s_empty_uq = extract_package_size("500", "", "100 גרם", "פסטה פנה")
    assert (s_empty_uq.normalized_amount, s_empty_uq.normalized_unit, s_empty_uq.size_source) == (
        Decimal("500.00"),
        "g",
        "XML_FIELDS",
    )

    # 2. UnitQty='יחידות' and Quantity=0 -> pack_count=1, normalized_amount=1.00, unit='unit'
    s_zero = extract_package_size("0", "יחידות", "יחידות", "כוסברה טרייה")
    assert (s_zero.normalized_amount, s_zero.normalized_unit, s_zero.pack_count, s_zero.size_source) == (
        Decimal("1.00"),
        "unit",
        1,
        "XML_FIELDS",
    )

    # 3. Name regex ALWAYS refines unit-resolved XML (multipacks, liters, grams, unit counts)
    s_mp1 = extract_package_size("1", "יחידות", "יחידות", "מעדן חלבון 4X140ג")
    assert (s_mp1.normalized_amount, s_mp1.normalized_unit, s_mp1.pack_count, s_mp1.size_source) == (
        Decimal("560.00"),
        "g",
        4,
        "NAME_REGEX",
    )
    s_mp2 = extract_package_size("1", "יחידות", "יחידות", "מים מינרליים 6*1.5 ליטר")
    assert (s_mp2.normalized_amount, s_mp2.normalized_unit, s_mp2.pack_count) == (
        Decimal("9000.00"),
        "ml",
        6,
    )
    s_lit = extract_package_size("1", "יחידות", "יחידות", "משקה סויה 1.5 ל׳")
    assert (s_lit.normalized_amount, s_lit.normalized_unit, s_lit.pack_count) == (
        Decimal("1500.00"),
        "ml",
        1,
    )
    s_eggs = extract_package_size("0", "יחידות", "יחידות", "ביצים טריות L 12 יח'")
    assert (s_eggs.normalized_amount, s_eggs.normalized_unit, s_eggs.pack_count) == (
        Decimal("12.00"),
        "unit",
        12,
    )

    # Meter-measured paper goods must NOT misparse truncated '48 ג[לילים]' as 48 grams
    s_toilet = extract_package_size("40", "מטרים", "100 מטרים", "נייר טואלט לילי 48 ג")
    assert s_toilet.normalized_unit is None and s_toilet.size_source == "NONE"

    # Unparseable item -> normalized_amount=None, size_source='NONE'
    s_none = extract_package_size("", "לא ידוע", "לא ידוע", "מברשת שיניים רכה")
    assert (s_none.normalized_amount, s_none.normalized_unit, s_none.size_source) == (None, None, "NONE")

    # 4. Cross-chain resolution: majority vote wins; g/ml preferred over unit; incompatible g vs ml sets size_conflict
    maj_obs = [
        {"chain_id": "7290027600007", "raw_name": "טחינה גולמית 500 גרם", "quantity": "500", "unit_qty": "גרם", "unit_of_measure": "100 גרם"},
        {"chain_id": "7290058140886", "raw_name": "טחינה גולמית 500 גר", "quantity": "1", "unit_qty": "יחידות", "unit_of_measure": "יחידות"},
        {"chain_id": "7290803800003", "raw_name": "טחינה גולמית", "quantity": "1000", "unit_qty": "גרם", "unit_of_measure": "100 גרם"},
    ]
    res_maj = resolve_product_canonical(maj_obs)
    assert res_maj["normalized_amount"] == Decimal("500.00")
    assert res_maj["normalized_unit"] == "g"
    assert res_maj["size_conflict"] is False

    incompat_obs = [
        {"chain_id": "7290027600007", "raw_name": "ממרח מיוחד", "quantity": "400", "unit_qty": "גרם", "unit_of_measure": "100 גרם"},
        {"chain_id": "7290803800003", "raw_name": "ממרח מיוחד", "quantity": "400", "unit_qty": "מיליליטר", "unit_of_measure": "100 מיליליטר"},
    ]
    res_inc = resolve_product_canonical(incompat_obs)
    assert res_inc["size_conflict"] is True


def test_m3_size_conflict_permutation_invariance() -> None:
    chain_ids = ["7290027600007", "7290058140886", "7290696200003", "7290803800003"]

    # [100, 102, 104, 104]: unique largest 2%-tolerance cluster [102, 104, 104] (3/4 > 50%) -> no conflict
    results_4: set[tuple[Decimal | None, str | None, bool]] = set()
    for perm in itertools.permutations([100, 102, 104, 104]):
        obs = [
            {
                "chain_id": chain_ids[idx],
                "raw_name": "מוצר בדיקה",
                "quantity": str(amt),
                "unit_qty": "גרם",
                "unit_of_measure": "100 גרם",
            }
            for idx, amt in enumerate(perm)
        ]
        res = resolve_product_canonical(obs)
        results_4.add((res["normalized_amount"], res["normalized_unit"], bool(res["size_conflict"])))
    assert results_4 == {(Decimal("104.00"), "g", False)}

    # [100, 102, 104]: two equally large distinct 2%-tolerance clusters [100, 102] and [102, 104] -> size_conflict=True
    results_3: set[tuple[Decimal | None, str | None, bool]] = set()
    for perm in itertools.permutations([100, 102, 104]):
        obs = [
            {
                "chain_id": chain_ids[idx],
                "raw_name": "מוצר בדיקה",
                "quantity": str(amt),
                "unit_qty": "גרם",
                "unit_of_measure": "100 גרם",
            }
            for idx, amt in enumerate(perm)
        ]
        res = resolve_product_canonical(obs)
        results_3.add((res["normalized_amount"], res["normalized_unit"], bool(res["size_conflict"])))
    assert results_3 == {(Decimal("104.00"), "g", True)}


def test_m3_categories_taxonomy_covers_owner_basket_and_deterministic_rules() -> None:
    cat_csv = PROJECT_ROOT / "data" / "categories.csv"
    cats = load_categories_csv(cat_csv)
    slugs = {str(c["slug"]) for c in cats}
    non_other = slugs - {"other"}
    assert 30 <= len(non_other) <= 50

    # Verify every packaged item in data/owner_basket.csv maps cleanly to a real canonical category (not 'other')
    packaged_owner_basket_samples = [
        ("חלב תנובה טרי 3% 1 ליטר", "ml", "dairy_milk"),
        ("קוטג' תנובה 5% 250 גרם", "g", "dairy_cottage"),
        ("גבינה לבנה סקי 5% 250 גרם", "g", "dairy_white_cheese"),
        ("גבינה צהובה עמק 28% 200 גרם", "g", "dairy_yellow_cheese"),
        ("מעדן חלבון וניל גו 200 גרם", "g", "dairy_protein_pudding"),
        ("ביצים טריות L 12 יח'", "unit", "eggs"),
        ("שימורי טונה בשמן סטארקיסט 160 גרם", "g", "canned_tuna_fish"),
        ("לחם אחיד פרוס אנג'ל 750 גרם", "g", "bakery_bread"),
        ("אורז בסמטי סוגת 1 ק\"ג", "g", "grains_rice"),
        ("פסטה פנה ברילה 500 גרם", "g", "grains_pasta_noodles"),
        ("שמן זית כתית מעולה יד מרדכי 750 מ\"ל", "ml", "oils_olive"),
        ("רסק עגבניות מרוכז 260 גרם", "g", "canned_tomatoes_paste"),
        ("טחינה גולמית בארכה 500 גרם", "g", "spreads_tahini"),
        ("חומוס אחלה 400 גרם", "g", "spreads_hummus"),
        ("שיבולת שועל קוואקר 500 גרם", "g", "grains_oats"),
        ("קפה טורקי עלית 200 גרם", "g", "coffee"),
        ("מלח שולחן 1 ק\"ג", "g", "salt"),
        ("פלפל שחור טחון 80 גרם", "g", "spices_seasonings"),
    ]
    for name, unit, expected_slug in packaged_owner_basket_samples:
        assert expected_slug in non_other
        matched = match_deterministic_category(name, unit, valid_category_slugs=non_other)
        assert matched == expected_slug, f"Expected {name!r} ({unit}) -> {expected_slug}, got {matched}"

    # Verify negative exclusions and unit-compatibility gating prevent false matches on dairy_milk
    assert (
        match_deterministic_category("שוקולד חלב פרה 100 גרם", "g", valid_category_slugs=non_other)
        == "snacks_chocolate_candy"
    )
    assert match_deterministic_category("שוקולד חלב נוזלי 200 מ\"ל", "ml", valid_category_slugs=non_other) is None
    assert match_deterministic_category("חלב קוקוס 400 מ\"ל", "ml", valid_category_slugs=non_other) is None
    assert (
        match_deterministic_category("משקה סויה תנובה 1 ליטר", "ml", valid_category_slugs=non_other)
        == "beverages_milk_alternatives"
    )
    # Unit-gating: dairy_milk requires 'ml'; gram-labeled milk powder/item stays None (PENDING)
    assert match_deterministic_category("חלב טרי 500 גרם", "g", valid_category_slugs=non_other) is None
    assert match_deterministic_category("חלב טרי", None, valid_category_slugs=non_other) is None
    assert match_deterministic_category("סבון שמן זית 500 מ\"ל", "ml", valid_category_slugs=non_other) is None
    assert (
        match_deterministic_category("רוטב פסטה עגבניות 400 גרם", "g", valid_category_slugs=non_other)
        == "sauces_condiments"
    )
    assert (
        match_deterministic_category("פריכיות אורז מלא 100 גרם", "g", valid_category_slugs=non_other)
        == "bakery_crackers_cookies"
    )
    assert match_deterministic_category("בירה שחורה מאלט 1.5 ליטר", "ml", valid_category_slugs=non_other) is None

    # Brand & explicit attribute helpers
    assert extract_deterministic_brand("חלב תנובה טרי 3%", "תנובה") == "תנובה"
    assert extract_deterministic_brand("נוזל כלים פיירי לימון", "דיפלומט מפיצים") == "פיירי"
    assert extract_deterministic_brand("מוצר אלמוני", "דיפלומט מפיצים") is None
    attrs = extract_explicit_attributes("יוגורט חלבון 0% ללא סוכר בטעם תות ללא לקטוז", "dairy_protein_pudding")
    assert attrs == {
        "fat_percent": 0,
        "sugar_free": True,
        "lactose_free": True,
        "flavor": "תות",
    }


def test_m3_loader_preserves_enrichments_and_manual_overrides_on_reingestion(
    isolated_test_db: str, tmp_path: Path  # noqa: F811
) -> None:
    dsn = isolated_test_db
    today_ymd = dt.datetime.now(ISRAEL_TZ).strftime("%Y%m%d")

    pf1 = tmp_path / f"PriceFull7290058140886-001-050-{today_ymd}-060000.xml"
    pf1.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID><Items>"
        "<Item><ItemCode>7290000042442</ItemCode><ItemName>חלב תנובה טרי 3% 1 ליטר</ItemName><ManufacturerName>תנובה</ManufacturerName><bIsWeighted>0</bIsWeighted><UnitQty>ליטר</UnitQty><Quantity>1</Quantity><ItemPrice>7.10</ItemPrice></Item>"
        "<Item><ItemCode>7290000066318</ItemCode><ItemName>מארז מיוחד א</ItemName><ManufacturerName>עלית</ManufacturerName><bIsWeighted>0</bIsWeighted><UnitQty>גרם</UnitQty><Quantity>200</Quantity><ItemPrice>14.90</ItemPrice></Item>"
        "</Items></Root>",
        encoding="utf-8",
    )

    with psycopg.connect(dsn) as conn:
        cid = ensure_chain(conn, "RAMI_LEVY")
        seed_categories_from_csv(conn, DATA_DIR / "categories.csv")
        ingest_stores_file(
            conn,
            FIXTURES / "Stores7290058140886-000-20261127-050500.xml",
            cid,
            cbs_csv=DATA_DIR / "cbs_localities.csv",
            coordinates_csv=DATA_DIR / "store_coordinates.csv",
        )
        assert ingest_price_full_file(conn, pf1, cid).status == "SUCCESS"

        # Deterministically classify milk (7290000042442)
        det_stats = classify_deterministic_products(conn)
        assert det_stats["newly_classified"] == 1

        # Apply MANUAL override on 7290000066318 via import-review
        manual_csv = tmp_path / "manual.csv"
        manual_csv.write_text(
            "barcode,display_name,manufacturer,normalized_amount,normalized_unit,pack_count,category_slug,brand,attributes_json\n"
            '7290000066318,קפה טורקי מובחר,עלית,250.00,g,1,coffee,עלית,"{""sugar_free"": true}"\n',
            encoding="utf-8",
        )
        imp = import_manual_review_csv(conn, manual_csv)
        assert imp["updated"] == 1

        # Re-ingest a newer PriceFull where BOTH items change raw_name & price!
        pf2 = tmp_path / f"PriceFull7290058140886-001-050-{today_ymd}-090000.xml"
        pf2.write_text(
            "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID><Items>"
            "<Item><ItemCode>7290000042442</ItemCode><ItemName>חלב תנובה טרי מהדרין 3% קרטון 1 ליטר</ItemName><ManufacturerName>תנובה</ManufacturerName><bIsWeighted>0</bIsWeighted><UnitQty>ליטר</UnitQty><Quantity>1</Quantity><ItemPrice>7.30</ItemPrice></Item>"
            "<Item><ItemCode>7290000066318</ItemCode><ItemName>מארז מיוחד ב שגוי</ItemName><ManufacturerName>עלית</ManufacturerName><bIsWeighted>0</bIsWeighted><UnitQty>גרם</UnitQty><Quantity>100</Quantity><ItemPrice>15.50</ItemPrice></Item>"
            "</Items></Root>",
            encoding="utf-8",
        )
        assert ingest_price_full_file(conn, pf2, cid).status == "SUCCESS"
        recomp = recompute_all_product_sizes(conn)
        assert recomp["manual_source_skipped"] == 1

        with conn.cursor() as cur:
            cur.execute(
                "SELECT display_name, brand, category_slug, classification_status, classification_source, "
                "normalized_amount, attributes, search_text FROM products WHERE barcode = '7290000042442';"
            )
            m_dn, m_br, m_cat, m_st, m_src, m_amt, m_att, m_srch = cur.fetchone()
            assert m_dn == "חלב תנובה טרי מהדרין 3% קרטון 1 ליטר"
            assert (m_br, m_cat, m_st, m_src, m_amt) == ("תנובה", "dairy_milk", "DONE", "DETERMINISTIC", Decimal("1000.00"))
            assert m_att == {"fat_percent": 3}
            assert "מהדרין" in m_srch and "תנובה" in m_srch and "חלב" in m_srch

            cur.execute(
                "SELECT display_name, brand, category_slug, classification_status, classification_source, "
                "normalized_amount, attributes, search_text FROM products WHERE barcode = '7290000066318';"
            )
            c_dn, c_br, c_cat, c_st, c_src, c_amt, c_att, c_srch = cur.fetchone()
            # MANUAL override was completely protected from both PriceFull re-ingestion and recompute-sizes!
            assert (c_dn, c_br, c_cat, c_st, c_src, c_amt) == (
                "קפה טורקי מובחר",
                "עלית",
                "coffee",
                "DONE",
                "MANUAL",
                Decimal("250.00"),
            )
            assert c_att == {"sugar_free": True}
            assert "קפה" in c_srch and "עלית" in c_srch


def test_m3_openai_compatible_llm_classifier_batching_pacing_429_partial_and_priority(
    isolated_test_db: str, tmp_path: Path  # noqa: F811
) -> None:
    # Closed-attribute sanitizer drops forbidden/hallucinated keys & nulls
    cleaned = sanitize_explicit_attributes(
        {
            "fat_percent": 5.0,
            "sugar_free": True,
            "gluten_free": None,
            "flavor": "וניל",
            "calories": 250,
            "weight": "200g",
        }
    )
    assert cleaned == {"fat_percent": 5, "sugar_free": True, "flavor": "וניל"}
    assert len(ALLOWED_ATTRIBUTE_KEYS) == 8

    dsn = isolated_test_db
    today_ymd = dt.datetime.now(ISRAEL_TZ).strftime("%Y%m%d")

    coords_csv = tmp_path / "coords.csv"
    coords_csv.write_text(
        "chain_id,sub_chain_id,store_code,lat,lng,source,match_quality\n"
        "7290058140886,1,50,32.024538,34.798808,osm,precise\n"
        "7290027600007,2,18,32.008140,34.791799,osm,precise\n",
        encoding="utf-8",
    )
    shuf_stores = tmp_path / "Stores7290027600007-000-20261130-020000.xml"
    shuf_stores.write_text(
        "<Root><ChainID>7290027600007</ChainID><SubChains><SubChain><SubChainID>2</SubChainID>"
        "<SubChainName>שופרסל דיל</SubChainName><Stores><Store><StoreID>18</StoreID><StoreName>דיל חולון</StoreName>"
        "<Address>קרן היסוד 1</Address><City>6600</City></Store></Stores></SubChain></SubChains></Root>",
        encoding="utf-8",
    )

    # 4 active ambiguous items (1 in 2 chains, 3 in 1 chain) + 1 inactive/old item (> 7 days old)
    rl_pf = tmp_path / f"PriceFull7290058140886-001-050-{today_ymd}-060000.xml"
    rl_pf.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID><Items>"
        "<Item><ItemCode>7290000001005</ItemCode><ItemName>חטיף מלוח מסיבה 80 גרם</ItemName><ManufacturerName>אסם</ManufacturerName><bIsWeighted>0</bIsWeighted><UnitQty>גרם</UnitQty><Quantity>80</Quantity><ItemPrice>5.90</ItemPrice></Item>"
        "<Item><ItemCode>7290000001012</ItemCode><ItemName>מארז הפתעה מסתורי 100 גרם</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>גרם</UnitQty><Quantity>100</Quantity><ItemPrice>9.90</ItemPrice></Item>"
        "<Item><ItemCode>7290000001029</ItemCode><ItemName>מוצר עם קטגוריה שגויה 50 גרם</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>גרם</UnitQty><Quantity>50</Quantity><ItemPrice>4.90</ItemPrice></Item>"
        "<Item><ItemCode>7290000001036</ItemCode><ItemName>מוצר שיושמט חלקית 120 גרם</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>גרם</UnitQty><Quantity>120</Quantity><ItemPrice>7.90</ItemPrice></Item>"
        "</Items></Root>",
        encoding="utf-8",
    )
    shuf_pf = tmp_path / f"PriceFull7290027600007-002-018-{today_ymd}-060000.xml"
    shuf_pf.write_text(
        "<Root><ChainID>7290027600007</ChainID><SubChainID>002</SubChainID><StoreID>018</StoreID><Items>"
        "<Item><ItemCode>7290000001005</ItemCode><ItemName>חטיף מלוח מסיבה 80 גרם</ItemName><ManufacturerName>אסם</ManufacturerName><bIsWeighted>0</bIsWeighted><UnitQty>גרם</UnitQty><Quantity>80</Quantity><ItemPrice>6.20</ItemPrice></Item>"
        "</Items></Root>",
        encoding="utf-8",
    )

    with psycopg.connect(dsn) as conn:
        ensure_active_v1_chains(conn)
        seed_categories_from_csv(conn, DATA_DIR / "categories.csv")
        ingest_stores_file(conn, FIXTURES / "Stores7290058140886-000-20261127-050500.xml", "7290058140886", cbs_csv=DATA_DIR / "cbs_localities.csv", coordinates_csv=coords_csv)
        ingest_stores_file(conn, shuf_stores, "7290027600007", cbs_csv=DATA_DIR / "cbs_localities.csv", coordinates_csv=coords_csv)
        sync_store_coordinates(conn, coords_csv)
        assert ingest_price_full_file(conn, rl_pf, "7290058140886").status == "SUCCESS"
        assert ingest_price_full_file(conn, shuf_pf, "7290027600007").status == "SUCCESS"

        # Insert 1 inactive product (no active row in v_current_prices) and 1 MANUAL product
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO products (barcode, display_name, search_text, classification_status, classification_source) "
                "VALUES ('7290000009995', 'מוצר ישן לא פעיל', 'מוצר ישן לא פעיל', 'PENDING', 'NONE'), "
                "('7290000008882', 'מוצר ידני קבוע', 'מוצר ידני קבוע', 'DONE', 'MANUAL');"
            )
        conn.commit()

        fake_clock = [1000.0]
        sleeps: list[float] = []

        def _mono() -> float:
            return fake_clock[0]

        def _sleep(sec: float) -> None:
            sleeps.append(round(sec, 2))
            fake_clock[0] += sec

        call_batches: list[list[str]] = []
        http_attempts = [0]

        def _mock_llm_transport(req: httpx.Request) -> httpx.Response:
            http_attempts[0] += 1
            assert req.headers["authorization"] == "Bearer test-free-key"
            assert str(req.url) == "https://mock-llm.local/v1/chat/completions"
            body = json.loads(req.content.decode("utf-8"))
            assert body["model"] == "mock-free-flash-lite"
            assert body["reasoning_effort"] == "minimal"
            user_obj = json.loads(body["messages"][1]["content"])
            bcs = [p["barcode"] for p in user_obj["products"]]

            # First attempt simulates transient 429 -> triggers backoff and succeeds on retry!
            if http_attempts[0] == 1:
                return httpx.Response(429, headers={"Retry-After": "3"}, text="Rate limit burst")

            call_batches.append(bcs)
            if len(call_batches) == 1:
                # Batch 1: 7290000001005 (2 chains -> MUST be first!) -> DONE (0.94),
                #          7290000001012 -> low confidence 0.60 -> NEEDS_REVIEW (LOW_CONFIDENCE)
                out_items = [
                    {
                        "barcode": "7290000001005",
                        "brand": "אסם",
                        "category_slug": "snacks_salty_nuts",
                        "attributes": {"gluten_free": True, "hallucinated_kcal": 400},
                        "confidence_score": 0.94,
                    },
                    {
                        "barcode": "7290000001012",
                        "brand": None,
                        "category_slug": "other",
                        "attributes": {},
                        "confidence_score": 0.60,
                    },
                ]
            else:
                # Batch 2: partial batch! Returns invalid category on 1029 (-> FAILED / INVALID_SCHEMA)
                #          and OMITS 1036 (-> MUST remain PENDING for retry!)
                out_items = [
                    {
                        "barcode": "7290000001029",
                        "brand": "מותג",
                        "category_slug": "non_existent_taxonomy_slug",
                        "attributes": {},
                        "confidence_score": 0.90,
                    }
                ]
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": json.dumps({"items": out_items}, ensure_ascii=False)}}]},
            )

        cfg = Settings(
            _env_file=None,
            llm_base_url="https://mock-llm.local/v1",
            llm_api_key="test-free-key",
            llm_model="mock-free-flash-lite",
            llm_batch_size=2,
            llm_rpm_limit=10,  # 6.0s proactive interval
            llm_enrichment_version=1,
            llm_confidence_threshold=0.75,
            llm_reasoning_effort="minimal",
        )
        caller = build_openai_compatible_caller(
            settings=cfg,
            transport=httpx.MockTransport(_mock_llm_transport),
            max_retries=2,
            base_backoff_sec=1.0,
            monotonic_fn=_mono,
            sleep_fn=_sleep,
        )

        stats = classify_pending_products(conn, settings=cfg, llm_caller=caller, active_only=True, batch_size=2)
        assert stats["eligible"] == 4  # Inactive 9995 & MANUAL 8882 excluded!
        assert call_batches[0][0] == "7290000001005"  # Multi-chain barcode prioritized first!
        assert stats["done"] == 1
        assert stats["needs_review"] == 1
        assert stats["failed"] == 1
        assert stats["left_pending"] == 1  # Omitted 1036 kept PENDING!
        # Verified both Retry-After (3.0s) backoff AND 6.0s RPM pacing occurred
        assert any(s >= 3.0 for s in sleeps) and any(s >= 6.0 for s in sleeps)

        with conn.cursor() as cur:
            cur.execute("SELECT barcode, classification_status, classification_source, review_reason, category_slug, attributes, search_text FROM products ORDER BY barcode ASC;")
            by_bc = {r[0]: r[1:] for r in cur.fetchall()}

        assert by_bc["7290000001005"][:4] == ("DONE", "LLM", None, "snacks_salty_nuts")
        assert by_bc["7290000001005"][4] == {"gluten_free": True}
        assert "חטיפים מלוחים" in by_bc["7290000001005"][5]
        assert by_bc["7290000001012"][:3] == ("NEEDS_REVIEW", "LLM", "LOW_CONFIDENCE")
        assert by_bc["7290000001029"][:3] == ("FAILED", "LLM", "INVALID_SCHEMA")
        assert by_bc["7290000001036"][:2] == ("PENDING", "NONE")
        assert by_bc["7290000009995"][:2] == ("PENDING", "NONE")
        assert by_bc["7290000008882"][:2] == ("DONE", "MANUAL")

        # Now test hitting daily RPD 429 cap mid-run: batch 1 commits, batch 2 hits persistent 429 -> exits cleanly!
        with conn.cursor() as cur:
            cur.execute("UPDATE products SET classification_status = 'PENDING', classification_source = 'NONE' WHERE barcode IN ('7290000001036', '7290000009995');")
        conn.commit()

        rpd_calls = [0]

        def _rpd_cap_transport(req: httpx.Request) -> httpx.Response:
            rpd_calls[0] += 1
            if rpd_calls[0] == 1:
                return httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "items": [
                                                {
                                                    "barcode": "7290000001036",
                                                    "brand": "אסם",
                                                    "category_slug": "snacks_salty_nuts",
                                                    "attributes": {},
                                                    "confidence_score": 0.91,
                                                }
                                            ]
                                        }
                                    )
                                }
                            }
                        ]
                    },
                )
            return httpx.Response(429, text="Daily RPD quota exhausted")

        rpd_caller = build_openai_compatible_caller(
            settings=cfg,
            transport=httpx.MockTransport(_rpd_cap_transport),
            max_retries=1,
            base_backoff_sec=0.5,
            monotonic_fn=_mono,
            sleep_fn=_sleep,
        )
        stats_rpd = classify_pending_products(conn, settings=cfg, llm_caller=rpd_caller, active_only=False, batch_size=1)
        assert stats_rpd["done"] == 1
        assert stats_rpd["stopped_early_rate_limit"] is True
        assert stats_rpd["left_pending"] == 1

        with conn.cursor() as cur:
            cur.execute("SELECT classification_status FROM products WHERE barcode = '7290000001036';")
            assert cur.fetchone()[0] == "DONE"  # Batch 1 committed durably!
            cur.execute("SELECT classification_status FROM products WHERE barcode = '7290000009995';")
            assert cur.fetchone()[0] == "PENDING"  # Batch 2 preserved PENDING for tomorrow!

        # Idempotency check: re-running active_only=True now finds 0 eligible PENDING active items -> 0 HTTP calls!
        stats_idem = classify_pending_products(
            conn,
            settings=cfg,
            llm_caller=lambda *_a: (_ for _ in ()).throw(AssertionError("Should not call LLM!")),
            active_only=True,
        )
        assert stats_idem["eligible"] == 0


def test_m3_calibrated_outliers_review_cli_search_api_and_eval_script(
    isolated_test_db: str, tmp_path: Path  # noqa: F811
) -> None:
    dsn = isolated_test_db
    today_ymd = dt.datetime.now(ISRAEL_TZ).strftime("%Y%m%d")

    coords_csv = tmp_path / "coords.csv"
    coords_csv.write_text(
        "chain_id,sub_chain_id,store_code,lat,lng,source,match_quality\n"
        "7290058140886,1,50,32.024538,34.798808,osm,precise\n"
        "7290058140886,1,718,32.022349,34.778351,osm,precise\n",
        encoding="utf-8",
    )

    # Build 7 olive oil products (ml -> price_per_100), 6 egg products (unit -> price_per_unit),
    # and 3 coffee products (< 5 barcodes -> skipped!)
    # Store 50 & Store 718 both carry barcode 2001 (testing distinct-barcode median vs store-count bias)
    items_50 = [
        # Olive oil (1000ml): normal ~3.0-4.5 per 100ml (including 2.5 vs 4.5 normal spread -> NOT flagged)
        ("7290000002002", "שמן זית א 1 ליטר", "ליטר", "1", "30.00"),  # 3.00 / 100ml (in 2 stores!)
        ("7290000002019", "שמן זית ב 1 ליטר", "ליטר", "1", "35.00"),  # 3.50 / 100ml
        ("7290000002026", "שמן זית ג 1 ליטר", "ליטר", "1", "40.00"),  # 4.00 / 100ml (category median = 3.50)
        ("7290000002033", "שמן זית ד 1 ליטר", "ליטר", "1", "25.00"),  # 2.50 / 100ml (0.71x -> NOT outlier)
        ("7290000002040", "שמן זית באג נמוך", "ליטר", "10", "5.00"),  # 0.50 / 100ml (< 0.2 * 3.50 = 0.70 -> LOW OUTLIER!)
        ("7290000002057", "שמן זית באג גבוה", "מיליליטר", "100", "25.00"),  # 25.00 / 100ml (> 5.0 * 3.50 = 17.50 -> HIGH OUTLIER!)
        ("7290000002064", "שמן זית כמהין ידני", "מיליליטר", "100", "40.00"),  # 40.00 / 100ml but MANUAL -> NEVER flagged!
        # Eggs (unit, 12-pack): normal ~1.20 per unit (14.40 / 12); one bug item at 12.00 per unit (10x -> HIGH OUTLIER!)
        ("7290000003009", "ביצים א 12 יח'", "יחידות", "12", "14.40"),  # 1.20 / unit
        ("7290000003016", "ביצים ב 12 יח'", "יחידות", "12", "14.40"),  # 1.20 / unit
        ("7290000003023", "ביצים ג 12 יח'", "יחידות", "12", "15.60"),  # 1.30 / unit
        ("7290000003030", "ביצים ד 12 יח'", "יחידות", "12", "13.20"),  # 1.10 / unit
        ("7290000003047", "ביצים באג אריזה", "יחידות", "1", "14.40"),   # 14.40 / unit (> 5.0 * 1.20 = 6.00 -> HIGH OUTLIER!)
        # Small category (< 5 distinct barcodes): coffee with only 3 items -> MUST be skipped!
        ("7290000004006", "קפה א 200 גרם", "גרם", "200", "14.00"),
        ("7290000004013", "קפה ב 200 גרם", "גרם", "200", "15.00"),
        ("7290000004020", "קפה חריג קטן 200 גרם", "גרם", "200", "190.00"),
    ]
    xml_items_50 = "".join(
        f"<Item><ItemCode>{bc}</ItemCode><ItemName>{nm}</ItemName><bIsWeighted>0</bIsWeighted>"
        f"<UnitQty>{uq}</UnitQty><Quantity>{q}</Quantity><ItemPrice>{pr}</ItemPrice></Item>"
        for bc, nm, uq, q, pr in items_50
    )
    pf_50 = tmp_path / f"PriceFull7290058140886-001-050-{today_ymd}-060000.xml"
    pf_50.write_text(
        f"<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID><Items>{xml_items_50}</Items></Root>",
        encoding="utf-8",
    )
    pf_718 = tmp_path / f"PriceFull7290058140886-001-718-{today_ymd}-060000.xml"
    pf_718.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>718</StoreID><Items>"
        "<Item><ItemCode>7290000002002</ItemCode><ItemName>שמן זית א 1 ליטר</ItemName><bIsWeighted>0</bIsWeighted><UnitQty>ליטר</UnitQty><Quantity>1</Quantity><ItemPrice>30.00</ItemPrice></Item>"
        "</Items></Root>",
        encoding="utf-8",
    )

    with psycopg.connect(dsn) as conn:
        ensure_active_v1_chains(conn)
        seed_categories_from_csv(conn, DATA_DIR / "categories.csv")
        ingest_stores_file(conn, FIXTURES / "Stores7290058140886-000-20261127-050500.xml", "7290058140886", cbs_csv=DATA_DIR / "cbs_localities.csv", coordinates_csv=coords_csv)
        sync_store_coordinates(conn, coords_csv)
        assert ingest_price_full_file(conn, pf_50, "7290058140886").status == "SUCCESS"
        assert ingest_price_full_file(conn, pf_718, "7290058140886").status == "SUCCESS"

        with conn.cursor() as cur:
            cur.execute(
                "UPDATE products SET category_slug = 'oils_olive', brand = 'יד מרדכי', classification_status = 'DONE', classification_source = 'DETERMINISTIC' "
                "WHERE barcode LIKE '72900000020%' AND barcode <> '7290000002064';"
            )
            cur.execute(
                "UPDATE products SET category_slug = 'oils_olive', brand = 'בוטיק', classification_status = 'DONE', classification_source = 'MANUAL' "
                "WHERE barcode = '7290000002064';"
            )
            cur.execute(
                "UPDATE products SET category_slug = 'eggs', classification_status = 'DONE', classification_source = 'LLM' "
                "WHERE barcode LIKE '72900000030%';"
            )
            cur.execute(
                "UPDATE products SET category_slug = 'coffee', classification_status = 'DONE', classification_source = 'LLM' "
                "WHERE barcode LIKE '72900000040%';"
            )
        conn.commit()
        recompute_all_product_sizes(conn)

        out_res = detect_price_outliers(conn, min_category_barcodes=5, low_factor=0.2, high_factor=5.0)
        assert out_res["categories_evaluated"] == 2  # oils_olive (6 non-manual) & eggs (5)
        assert out_res["categories_skipped_insufficient_barcodes"] == 1  # coffee (3 < 5)
        assert set(out_res["flagged_barcodes"]) == {
            "7290000002040",  # olive oil < 0.2x
            "7290000002057",  # olive oil > 5.0x
            "7290000003047",  # eggs > 5.0x
        }

        # Export NEEDS_REVIEW -> edit CSV -> import-review roundtrip
        rev_csv = tmp_path / "needs_review.csv"
        exported_cnt = export_needs_review_csv(conn, rev_csv)
        assert exported_cnt == 3

        rows = list(csv.DictReader(rev_csv.open("r", encoding="utf-8")))
        assert {r["review_reason"] for r in rows} == {"PRICE_OUTLIER"}
        for r in rows:
            if r["barcode"] == "7290000003047":
                r["normalized_amount"] = "12"
                r["normalized_unit"] = "unit"
                r["pack_count"] = "12"
                r["brand"] = "תנובה"
        fixed_csv = tmp_path / "fixed_review.csv"
        with fixed_csv.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows([r for r in rows if r["barcode"] == "7290000003047"])

        imp_res = import_manual_review_csv(conn, fixed_csv)
        assert imp_res == {"updated": 1, "skipped_missing_barcode": 0}

        with conn.cursor() as cur:
            cur.execute("SELECT classification_status, classification_source, review_reason, pack_count, search_text FROM products WHERE barcode = '7290000003047';")
            st, src, rsn, pcnt, srch = cur.fetchone()
            assert (st, src, rsn, pcnt) == ("DONE", "MANUAL", None, 12)
            assert "תנובה" in srch and "ביצים" in srch

        # Verify select_category_candidates excludes remaining PRICE_OUTLIER items and includes fixed MANUAL item
        override_gen = app.dependency_overrides[get_db]()
        db_sess = next(override_gen)
        try:
            egg_cands = select_category_candidates(db_sess, "eggs", "unit")
            assert "7290000003047" in {c["barcode"] for c in egg_cands}
            oil_cands = select_category_candidates(db_sess, "oils_olive", "ml")
            oil_bcs = {c["barcode"] for c in oil_cands}
            assert "7290000002040" not in oil_bcs
            assert "7290000002057" not in oil_bcs
        finally:
            db_sess.close()

        # Verify evaluation script metrics breakdown (DETERMINISTIC vs LLM)
        eval_csv = tmp_path / "eval_labeled.csv"
        eval_csv.write_text(
            "barcode,is_size_parseable,expected_amount,expected_unit,expected_pack_count,expected_category_slug\n"
            "7290000002002,true,1000,ml,1,oils_olive\n"
            "7290000003009,true,12,unit,12,eggs\n"
            "7290000004006,true,200,g,1,tea_infusions\n",
            encoding="utf-8",
        )
        ev_rep = evaluate_against_db(conn, eval_csv)
        assert ev_rep["eval_size_accuracy"]["size_accuracy_pct"] == 100.0
        by_src = ev_rep["eval_category_accuracy"]["by_classification_source"]
        assert by_src["DETERMINISTIC"] == {"evaluated": 1, "correct": 1, "accuracy_pct": 100.0}
        assert by_src["LLM"] == {"evaluated": 2, "correct": 1, "accuracy_pct": 50.0}

        # Verify template generator enforces 100-200 bounds and writes valid CSV
        tmpl_csv = tmp_path / "tmpl.csv"
        tmpl_rep = generate_stratified_eval_template(conn, tmpl_csv, total_size=100)
        assert tmpl_rep["rows_written"] == 15  # 15 active items in this synthetic DB

    # Verify REST API endpoints: GET /api/v1/categories & GET /api/v1/products/search category + brand matching
    client = TestClient(app)
    r_cats = client.get("/api/v1/categories")
    assert r_cats.status_code == 200
    assert len(r_cats.json()) == 50

    r_srch_cat = client.get("/api/v1/products/search", params={"q": "קוטג'"})
    assert r_srch_cat.status_code == 200
    assert r_srch_cat.json()["matching_categories"][0]["slug"] == "dairy_cottage"

    # Searching by enriched brand ("יד מרדכי") finds the olive oil products even though "יד מרדכי" wasn't in raw ItemName!
    r_srch_brand = client.get(
        "/api/v1/products/search",
        params={"q": "יד מרדכי", "lat": 32.024, "lng": 34.798, "radius_km": 5},
    )
    assert r_srch_brand.status_code == 200
    assert any(p["barcode"] == "7290000002002" for p in r_srch_brand.json()["products"])
