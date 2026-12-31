from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from app.etl.normalize import (
    ean13_check_digit_ok,
    extract_package_size,
    normalize_barcode,
    normalize_search_text,
    normalize_store_code,
    parse_israel_timestamp,
    resolve_product_canonical,
)
from app.etl.parser import (
    load_cbs_localities,
    parse_price_full_xml,
    parse_promo_full_xml,
    parse_stores_xml,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
CBS_CSV = Path(__file__).resolve().parent.parent / "data" / "cbs_localities.csv"


def test_store_code_normalization() -> None:
    assert normalize_store_code("050") == "50"
    assert normalize_store_code("718") == "718"
    assert normalize_store_code("000") == "0"


def test_barcode_rules_spec_v23() -> None:
    # Standard valid EAN-13
    r_ok = normalize_barcode("7290000042442", "0")
    assert r_ok.barcode == "7290000042442"
    assert not r_ok.invalid_ean13_check

    # 13-digit with invalid check digit -> kept, flagged separately
    r_bad_cd = normalize_barcode("7290000042449", "0")
    assert r_bad_cd.barcode == "7290000042449"
    assert r_bad_cd.invalid_ean13_check

    # 11-digit & 12-digit leading-zero-stripped imports -> padded to 13 if valid EAN-13
    r_11 = normalize_barcode("11182700954", "0")
    assert r_11.barcode == "0011182700954"
    assert ean13_check_digit_ok(r_11.barcode)

    r_11_invalid = normalize_barcode("11182700959", "0")
    assert r_11_invalid.barcode is None

    # 8-digit EAN-8 -> kept as 8 digits
    r_8 = normalize_barcode("72900009", "0")
    assert r_8.barcode == "72900009"

    # Short internal PLU, weighted item, non-digit -> rejected
    assert normalize_barcode("142", "0").barcode is None
    assert normalize_barcode("7290000042442", "1").barcode is None
    assert normalize_barcode("ABC1234567890", "0").barcode is None


def test_search_text_normalization_spec_sec6() -> None:
    # Geresh / gershayim stripped so קוטג' and קוטג match identically
    assert normalize_search_text("קוטג' 5% תנובה") == normalize_search_text("קוטג 5% תנובה")
    assert normalize_search_text('חלב טרי 3% - 1 ליטר', "תנובה Tnuva") == "חלב טרי 3% 1 ליטר תנובה tnuva"


def test_package_size_extraction_spec_v23() -> None:
    # UnitQty='לא ידוע' falls back to UnitOfMeasure
    s_lit = extract_package_size("1.50", "לא ידוע", "ליטר", "מים בטעם פירות")
    assert (s_lit.normalized_amount, s_lit.normalized_unit, s_lit.size_source) == (
        Decimal("1500.00"),
        "ml",
        "XML_FIELDS",
    )

    # UnitQty='יחידות' and Quantity=0 -> pack_count = 1
    s_zero_u = extract_package_size("0.00", "יחידות", "יחידה", "פטרוזיליה מהדרין")
    assert (s_zero_u.normalized_amount, s_zero_u.normalized_unit, s_zero_u.pack_count) == (
        Decimal("1.00"),
        "unit",
        1,
    )

    # Unit-resolved XML still runs name regex (upgrades to g/ml or multipack count)
    s_berries = extract_package_size("1.00", "יחידות", "יחידות", "אוכמניות 125 גרם")
    assert (s_berries.normalized_amount, s_berries.normalized_unit, s_berries.size_source) == (
        Decimal("125.00"),
        "g",
        "NAME_REGEX",
    )

    s_multi = extract_package_size("1.00", "יחידות", "יחידות", "מעדן חלבון 4*140 גרם")
    assert (s_multi.normalized_amount, s_multi.normalized_unit, s_multi.pack_count) == (
        Decimal("560.00"),
        "g",
        4,
    )


def test_cross_chain_canonical_resolution_and_size_conflict() -> None:
    # Non-truncating chain name preferred; g/ml preferred over unit
    obs = [
        {"chain_id": "7290058140886", "raw_name": "רוטב חריף טבסקו 60 מ", "quantity": Decimal("1"), "unit_qty": "יחידות", "unit_of_measure": "יחידות"},
        {"chain_id": "7290027600007", "raw_name": 'רוטב טבסקו משפחתי 60 מ"ל', "quantity": Decimal("60"), "unit_qty": "מיליליטר", "unit_of_measure": "100 מיליליטר"},
    ]
    res = resolve_product_canonical(obs)
    assert res["display_name"] == 'רוטב טבסקו משפחתי 60 מ"ל'
    assert res["normalized_amount"] == Decimal("60.00")
    assert res["normalized_unit"] == "ml"
    assert res["size_conflict"] is False

    # Contradictory g/ml sizes with no majority -> size_conflict = True
    conflict_obs = [
        {"chain_id": "7290027600007", "raw_name": "טבסקו 360 מ\"ל", "quantity": Decimal("360"), "unit_qty": "מיליליטר", "unit_of_measure": "100 מיליליטר"},
        {"chain_id": "7290696200003", "raw_name": "טבסקו משפחתי", "quantity": Decimal("60"), "unit_qty": "מיליליטר", "unit_of_measure": "מיליליטר 100"},
    ]
    res_c = resolve_product_canonical(conflict_obs)
    assert res_c["size_conflict"] is True


def test_israel_timestamp_to_utc() -> None:
    # November is IST (UTC+2)
    ts = parse_israel_timestamp("2026-11-27T12:00:00.000")
    assert ts is not None
    assert ts.hour == 10 and ts.tzinfo is not None


def test_parse_stores_variants_utf16_utf8bom_and_case() -> None:
    cbs = load_cbs_localities(CBS_CSV)

    # Rami Levy UTF-16 LE + <Root> + CBS 6600 -> חולון
    rl = parse_stores_xml(FIXTURES / "Stores7290058140886-000-20261127-050500.xml", cbs_map=cbs)
    by_code = {s.store_code: s for s in rl}
    assert "50" in by_code and "718" in by_code
    assert by_code["50"].city == "חולון"
    assert by_code["50"].address_raw == "תמנע 6"
    assert by_code["718"].city == "חולון"
    assert by_code["718"].address_raw == "סוקולוב 84"

    # Shufersal UTF-8 BOM + <Chain> root
    sh = parse_stores_xml(FIXTURES / "Stores7290027600007-000-20261127-020.xml", cbs_map=cbs)
    assert len(sh) >= 2
    assert sh[0].chain_id == "7290027600007"

    # Victory <SubChainId> & <ZipCode> mixed case + Hebrew <City>
    vic = parse_stores_xml(FIXTURES / "Stores7290696200003-000-20261127060100-060100.xml", cbs_map=cbs)
    vic_by_code = {s.store_code: s for s in vic}
    assert vic_by_code["39"].city == "חולון"
    assert vic_by_code["39"].zip_code is not None


def test_parse_pricefull_gz_and_cp1255_malformed() -> None:
    pf = parse_price_full_xml(FIXTURES / "PriceFull7290058140886-001-050-20261127-120007.gz")
    assert pf.store_code == "50"
    assert pf.rows_loaded >= 10
    assert pf.rows_rejected >= 2  # weighted items rejected
    assert pf.invalid_ean13_check_count >= 1
    assert any("חלב" in it.raw_name for it in pf.items.values())

    # windows-1255 + unclosed tag + short PLU + zero price
    pf_cp = parse_price_full_xml(FIXTURES / "PriceFull7290058140886-001-718-20261127-120005.xml")
    assert pf_cp.store_code == "718"
    assert pf_cp.rows_read == 3
    assert pf_cp.rows_loaded == 1
    assert pf_cp.rows_rejected == 2
    assert "7290000042442" in pf_cp.items
    assert pf_cp.items["7290000042442"].normalized_amount == Decimal("1000.00")


def test_parse_promo_current_and_legacy_schemas() -> None:
    cur = parse_promo_full_xml(FIXTURES / "PromoFull7290058140886-001-050-20261127-120108.xml")
    assert cur.rows_loaded > 0
    clubs = {f.club_id for f in cur.flags.values()}
    assert "0" in clubs
    assert any(c != "0" for c in clubs)

    leg = parse_promo_full_xml(FIXTURES / "promo7290058140886-039-202611191202.xml")
    assert leg.store_code == "39"
    assert leg.rows_loaded > 0


def test_non_finite_decimals_rejected_or_safely_ignored(tmp_path: Path) -> None:
    # Direct size_parser checks for NaN / Infinity / -Infinity quantities
    for bad_qty in ("NaN", "Infinity", "-Infinity"):
        sz = extract_package_size(bad_qty, "גרם", "100 גרם", "מוצר ללא מידה")
        assert (sz.normalized_amount, sz.normalized_unit, sz.pack_count, sz.size_source) == (
            None,
            None,
            1,
            "NONE",
        )

    # PriceFull XML with NaN / Infinity / -Infinity prices and NaN / Infinity quantities
    pf_xml = tmp_path / "PriceFull7290058140886-001-050-20261127-120000.xml"
    pf_xml.write_text(
        "<Root><ChainID>7290058140886</ChainID><SubChainID>001</SubChainID><StoreID>050</StoreID><Items>"
        "<Item><ItemCode>7290000042442</ItemCode><ItemName>מחיר NaN</ItemName><bIsWeighted>0</bIsWeighted>"
        "<UnitQty>גרם</UnitQty><Quantity>500</Quantity><ItemPrice>NaN</ItemPrice></Item>"
        "<Item><ItemCode>7290000066318</ItemCode><ItemName>מחיר אינסוף</ItemName><bIsWeighted>0</bIsWeighted>"
        "<UnitQty>גרם</UnitQty><Quantity>500</Quantity><ItemPrice>Infinity</ItemPrice></Item>"
        "<Item><ItemCode>7290000001005</ItemCode><ItemName>מחיר מינוס אינסוף</ItemName><bIsWeighted>0</bIsWeighted>"
        "<UnitQty>גרם</UnitQty><Quantity>500</Quantity><ItemPrice>-Infinity</ItemPrice></Item>"
        "<Item><ItemCode>7290000001012</ItemCode><ItemName>טחינה 250 גרם</ItemName><bIsWeighted>0</bIsWeighted>"
        "<UnitQty>גרם</UnitQty><Quantity>NaN</Quantity><ItemPrice>9.90</ItemPrice></Item>"
        "<Item><ItemCode>7290000001029</ItemCode><ItemName>מוצר ללא מידה בשם</ItemName><bIsWeighted>0</bIsWeighted>"
        "<UnitQty>גרם</UnitQty><Quantity>Infinity</Quantity><ItemPrice>5.50</ItemPrice></Item>"
        "</Items></Root>",
        encoding="utf-8",
    )
    parsed = parse_price_full_xml(pf_xml)
    assert parsed.rows_read == 5
    assert parsed.rows_loaded == 2
    assert parsed.rows_rejected == 3
    assert parsed.rejected_nonpositive_price_count == 3

    item_nan_qty = parsed.items["7290000001012"]
    assert item_nan_qty.price == Decimal("9.90")
    assert item_nan_qty.quantity is None
    assert (item_nan_qty.normalized_amount, item_nan_qty.normalized_unit, item_nan_qty.size_source) == (
        Decimal("250.00"),
        "g",
        "NAME_REGEX",
    )

    item_inf_qty = parsed.items["7290000001029"]
    assert item_inf_qty.price == Decimal("5.50")
    assert item_inf_qty.quantity is None
    assert (item_inf_qty.normalized_amount, item_inf_qty.normalized_unit, item_inf_qty.size_source) == (
        None,
        None,
        "NONE",
    )
