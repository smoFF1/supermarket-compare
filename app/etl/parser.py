from __future__ import annotations

import csv
import datetime as dt
import gzip
import io
import re
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from lxml import etree

from app.etl.normalize import (
    CHAIN_ID_TO_NAME_HE,
    extract_package_size,
    normalize_barcode,
    normalize_store_code,
    parse_israel_timestamp,
)

GZIP_MAGIC = b"\x1f\x8b"
ZIP_MAGIC = b"PK\x03\x04"


@dataclass
class StoreRecord:
    chain_id: str
    sub_chain_id: str
    store_code: str
    name: str
    address_raw: str | None
    city: str | None
    city_code_raw: str | None
    zip_code: str | None
    sub_chain_name: str | None = None


@dataclass
class ParsedPriceItem:
    barcode: str
    raw_name: str
    manufacturer: str | None
    price: Decimal
    price_updated_at: dt.datetime | None
    quantity: Decimal | None
    unit_qty: str | None
    unit_of_measure: str | None
    item_status: str | None
    normalized_amount: Decimal | None
    normalized_unit: str | None
    pack_count: int
    size_source: str


@dataclass
class ParsedPriceFile:
    chain_id: str
    sub_chain_id: str
    store_code: str
    rows_read: int = 0
    rows_loaded: int = 0
    rows_rejected: int = 0
    invalid_ean13_check_count: int = 0
    rejected_weighted_count: int = 0
    rejected_short_code_count: int = 0
    rejected_invalid_check_digit_count: int = 0
    rejected_nonpositive_price_count: int = 0
    items: dict[str, ParsedPriceItem] = field(default_factory=dict)
    recover_errors: int = 0


@dataclass
class ParsedPromoFlag:
    barcode: str
    promo_id: str
    club_id: str
    description: str | None
    ends_at: dt.datetime | None


@dataclass
class ParsedPromoFile:
    chain_id: str
    sub_chain_id: str
    store_code: str
    rows_read: int = 0
    rows_loaded: int = 0
    rows_rejected: int = 0
    invalid_ean13_check_count: int = 0
    rejected_weighted_count: int = 0
    rejected_short_code_count: int = 0
    rejected_invalid_check_digit_count: int = 0
    rejected_nonpositive_price_count: int = 0
    flags: dict[tuple[str, str], ParsedPromoFlag] = field(default_factory=dict)
    recover_errors: int = 0


def load_cbs_localities(csv_path: Path | None) -> dict[str, str]:
    if not csv_path or not csv_path.exists():
        return {}
    mapping: dict[str, str] = {}
    with csv_path.open("r", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            code = (row.get("cbs_code") or "").strip().lstrip("0") or "0"
            name = (row.get("name_he") or "").strip()
            if code and name:
                mapping[code] = name
    return mapping


def decompress_raw_bytes(raw: bytes) -> bytes:
    if raw[:2] == GZIP_MAGIC:
        return gzip.decompress(raw)
    if raw[:4] == ZIP_MAGIC:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            first = zf.infolist()[0]
            return zf.read(first)
    return raw


def decode_xml_to_utf8_bytes(data: bytes) -> bytes:
    """Auto-detect BOM / encoding declaration / windows-1255 and return clean UTF-8 XML bytes."""
    if data.startswith(b"\xef\xbb\xbf"):
        text = data.decode("utf-8-sig", errors="replace")
    elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16", errors="replace")
    else:
        head = data[:250].decode("ascii", errors="ignore")
        m = re.search(r'encoding=["\']([\w\-]+)["\']', head, re.I)
        decl_enc = m.group(1).lower() if m else None
        if decl_enc and decl_enc not in ("utf-8", "utf8"):
            try:
                text = data.decode(decl_enc)
            except LookupError:
                text = data.decode("windows-1255", errors="replace")
            except UnicodeDecodeError:
                text = data.decode("windows-1255", errors="replace")
        else:
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                text = data.decode("windows-1255", errors="replace")

    text = text.lstrip("\ufeff")
    # Strip XML declaration so lxml reads UTF-8 bytes without conflicting encoding header
    text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text, count=1)
    return text.encode("utf-8")


def _ci_children(elem: etree._Element) -> dict[str, str]:
    out: dict[str, str] = {}
    for ch in elem:
        if isinstance(ch.tag, str):
            out[ch.tag.lower()] = (ch.text or "").strip()
    return out


def _infer_city_when_zero(chain_id: str, name: str, address_raw: str | None) -> str | None:
    """Infer target locality when chain (e.g. Yohananof) publishes <City>0</City>."""
    if chain_id != "7290803800003":
        return None
    txt = f"{name} {address_raw or ''}"
    if "חולון" in txt:
        return "חולון"
    if "בת ים" in txt or "בת-ים" in txt:
        return "בת ים"
    if any(k in txt for k in ("ראשלצ", 'ראשל"צ', "ראשון לציון", "קניון הבאר")):
        return "ראשון לציון"
    if "אזור" in txt and "אזור התעשיה" not in txt and "אזור תעשיה" not in txt:
        return "אזור"
    if any(k in txt for k in ("תל אביב", 'ת"א', "יד אליהו", "יפו")):
        return "תל אביב-יפו"
    return None


def _resolve_sub_chain_name(
    raw_sub_name: str | None,
    raw_chain_name: str | None,
    chain_id: str,
) -> str | None:
    cand = (raw_sub_name or "").strip()
    if cand and not cand.isdigit():
        return cand[:100]
    c_name = (raw_chain_name or "").strip()
    if c_name and not c_name.isdigit():
        return c_name[:100]
    fb = CHAIN_ID_TO_NAME_HE.get(chain_id)
    return fb[:100] if fb else None


def parse_stores_xml(
    file_path: Path,
    cbs_map: dict[str, str] | None = None,
    fallback_chain_id: str | None = None,
) -> list[StoreRecord]:
    """Parse Stores XML accepting <Root> or <Chain> and case-insensitive tag names."""
    cbs = cbs_map or {}
    raw = decompress_raw_bytes(file_path.read_bytes())
    utf8_bytes = decode_xml_to_utf8_bytes(raw)

    parser = etree.XMLParser(recover=True, huge_tree=True)
    root = etree.fromstring(utf8_bytes, parser)
    if root is None:
        raise ValueError(f"Empty or unparseable Stores XML: {file_path}")
    if root.tag.lower() not in ("root", "chain"):
        raise ValueError(f"Unexpected Stores root tag <{root.tag}> in {file_path}")

    root_fields = _ci_children(root)
    chain_id = root_fields.get("chainid") or fallback_chain_id or ""
    root_chain_name = root_fields.get("chainname")

    records: list[StoreRecord] = []
    subchains = [el for el in root.iter() if isinstance(el.tag, str) and el.tag.lower() == "subchain"]
    if subchains:
        for sc in subchains:
            sc_fields = _ci_children(sc)
            sub_id = normalize_store_code(sc_fields.get("subchainid") or "1")
            sc_name_raw = sc_fields.get("subchainname")
            for st in sc.iter():
                if isinstance(st.tag, str) and st.tag.lower() == "store" and len(st) >= 2:
                    st_f = _ci_children(st)
                    sub_name = _resolve_sub_chain_name(
                        sc_name_raw or st_f.get("subchainname"), root_chain_name, chain_id
                    )
                    records.append(_build_store_record(chain_id, sub_id, sub_name, st_f, cbs))
    else:
        for st in root.iter():
            if isinstance(st.tag, str) and st.tag.lower() == "store" and len(st) >= 2:
                st_f = _ci_children(st)
                sub_id = normalize_store_code(
                    st_f.get("subchainid") or root_fields.get("subchainid") or "1"
                )
                sub_name = _resolve_sub_chain_name(
                    st_f.get("subchainname") or root_fields.get("subchainname"),
                    root_chain_name,
                    chain_id,
                )
                records.append(_build_store_record(chain_id, sub_id, sub_name, st_f, cbs))

    return records


def _build_store_record(
    chain_id: str,
    sub_chain_id: str,
    sub_chain_name: str | None,
    st_f: dict[str, str],
    cbs: dict[str, str],
) -> StoreRecord:
    store_code = normalize_store_code(st_f.get("storeid"))
    name = st_f.get("storename") or f"Store {store_code}"
    addr = st_f.get("address") or None
    if addr and addr.lower() == "unknown":
        addr_clean: str | None = "unknown"
    else:
        addr_clean = addr

    city_raw = st_f.get("city") or None
    city_resolved: str | None = None
    if city_raw:
        if city_raw.isdigit():
            norm_c = city_raw.lstrip("0") or "0"
            city_resolved = cbs.get(norm_c) if norm_c != "0" else None
        else:
            city_resolved = city_raw
    if city_resolved is None:
        city_resolved = _infer_city_when_zero(chain_id, name, addr_clean)

    zip_code = st_f.get("zipcode") or None
    return StoreRecord(
        chain_id=chain_id,
        sub_chain_id=sub_chain_id,
        store_code=store_code,
        name=name,
        address_raw=addr_clean,
        city=city_resolved,
        city_code_raw=city_raw,
        zip_code=zip_code,
        sub_chain_name=sub_chain_name,
    )


def parse_price_full_xml(
    file_path: Path,
    fallback_chain_id: str = "",
    fallback_sub_chain_id: str = "1",
    fallback_store_code: str = "0",
) -> ParsedPriceFile:
    """Stream-parse a PriceFull XML file using lxml.etree.iterparse(..., recover=True)."""
    raw = decompress_raw_bytes(file_path.read_bytes())
    utf8_bytes = decode_xml_to_utf8_bytes(raw)
    if not utf8_bytes.strip():
        raise ValueError(f"Empty PriceFull XML: {file_path}")

    chain_id = fallback_chain_id
    sub_chain_id = fallback_sub_chain_id
    store_code = fallback_store_code

    rows_read = 0
    rows_rejected = 0
    invalid_ean13_count = 0
    rej_weighted = 0
    rej_short = 0
    rej_invalid_cd = 0
    rej_nonpos_price = 0
    items: dict[str, ParsedPriceItem] = {}

    ctx = etree.iterparse(
        io.BytesIO(utf8_bytes),
        events=("end",),
        recover=True,
        huge_tree=True,
    )
    for _, elem in ctx:
        if not isinstance(elem.tag, str):
            continue
        tag_low = elem.tag.lower()
        if tag_low == "chainid" and elem.getparent() is not None and elem.getparent().getparent() is None:
            txt = (elem.text or "").strip()
            if txt and txt.lstrip("0"):
                chain_id = txt
        elif tag_low == "subchainid" and elem.getparent() is not None and elem.getparent().getparent() is None:
            sub_chain_id = normalize_store_code(elem.text)
        elif tag_low == "storeid" and elem.getparent() is not None and elem.getparent().getparent() is None:
            store_code = normalize_store_code(elem.text)
        elif tag_low == "item":
            rows_read += 1
            f = _ci_children(elem)
            bc = normalize_barcode(f.get("itemcode"), f.get("bisweighted"))
            if bc.barcode is None:
                rows_rejected += 1
                if bc.rejected_reason == "weighted":
                    rej_weighted += 1
                elif bc.rejected_reason == "invalid_check_digit":
                    rej_invalid_cd += 1
                else:
                    rej_short += 1
                elem.clear()
                continue

            price_str = f.get("itemprice") or ""
            try:
                price_val = Decimal(price_str)
            except InvalidOperation:
                rows_rejected += 1
                rej_nonpos_price += 1
                elem.clear()
                continue
            if price_val <= 0:
                rows_rejected += 1
                rej_nonpos_price += 1
                elem.clear()
                continue

            if bc.invalid_ean13_check:
                invalid_ean13_count += 1

            raw_name = (f.get("itemname") or f.get("itemnm") or bc.barcode)[:255]
            manufacturer_raw = f.get("manufacturename") or f.get("manufacturername") or None
            if manufacturer_raw in (None, "לא ידוע", ""):
                manufacturer = None
            else:
                manufacturer = manufacturer_raw[:150]

            qty_dec: Decimal | None = None
            if f.get("quantity"):
                try:
                    qty_dec = Decimal(f["quantity"]).quantize(Decimal("0.001"))
                except InvalidOperation:
                    qty_dec = None

            uq = (f.get("unitqty") or "")[:50] or None
            uom = (f.get("unitofmeasure") or "")[:50] or None
            sz = extract_package_size(f.get("quantity"), uq, uom, raw_name)
            pu_at = parse_israel_timestamp(f.get("priceupdatetime") or f.get("priceupdatedate"))

            items[bc.barcode] = ParsedPriceItem(
                barcode=bc.barcode,
                raw_name=raw_name,
                manufacturer=manufacturer,
                price=price_val.quantize(Decimal("0.01")),
                price_updated_at=pu_at,
                quantity=qty_dec,
                unit_qty=uq,
                unit_of_measure=uom,
                item_status=f.get("itemstatus") or None,
                normalized_amount=sz.normalized_amount,
                normalized_unit=sz.normalized_unit,
                pack_count=sz.pack_count,
                size_source=sz.size_source,
            )
            elem.clear()

    recover_errs = len(ctx.error_log)
    return ParsedPriceFile(
        chain_id=chain_id,
        sub_chain_id=sub_chain_id,
        store_code=store_code,
        rows_read=rows_read,
        rows_loaded=len(items),
        rows_rejected=rows_rejected,
        invalid_ean13_check_count=invalid_ean13_count,
        rejected_weighted_count=rej_weighted,
        rejected_short_code_count=rej_short,
        rejected_invalid_check_digit_count=rej_invalid_cd,
        rejected_nonpositive_price_count=rej_nonpos_price,
        items=items,
        recover_errors=recover_errs,
    )


def normalize_club_id(raw_club: str | None) -> str:
    s = (raw_club or "").strip()
    if not s or s == "0" or s.startswith("0 ") or s.startswith("0-"):
        return "0"
    return s[:100]


def parse_promo_full_xml(
    file_path: Path,
    fallback_chain_id: str = "",
    fallback_sub_chain_id: str = "1",
    fallback_store_code: str = "0",
) -> ParsedPromoFile:
    """Stream-parse PromoFull XML supporting both current Groups/Group/PromotionItems/PromotionItem and legacy PromotionItems/Item."""
    raw = decompress_raw_bytes(file_path.read_bytes())
    utf8_bytes = decode_xml_to_utf8_bytes(raw)
    if not utf8_bytes.strip():
        raise ValueError(f"Empty PromoFull XML: {file_path}")

    chain_id = fallback_chain_id
    sub_chain_id = fallback_sub_chain_id
    store_code = fallback_store_code

    flags: dict[tuple[str, str], ParsedPromoFlag] = {}
    rows_read = 0
    rows_rejected = 0
    invalid_ean13_count = 0
    rej_weighted = 0
    rej_short = 0
    rej_invalid_cd = 0

    ctx = etree.iterparse(
        io.BytesIO(utf8_bytes),
        events=("end",),
        recover=True,
        huge_tree=True,
    )
    for _, elem in ctx:
        if not isinstance(elem.tag, str):
            continue
        tag_low = elem.tag.lower()
        if tag_low == "chainid" and elem.getparent() is not None and elem.getparent().getparent() is None:
            txt = (elem.text or "").strip()
            if txt and txt.lstrip("0"):
                chain_id = txt
        elif tag_low == "subchainid" and elem.getparent() is not None and elem.getparent().getparent() is None:
            sub_chain_id = normalize_store_code(elem.text)
        elif tag_low == "storeid" and elem.getparent() is not None and elem.getparent().getparent() is None:
            store_code = normalize_store_code(elem.text)
        elif tag_low == "promotion":
            pf = _ci_children(elem)
            promo_id = (pf.get("promotionid") or "").strip()[:50]
            if promo_id:
                desc = pf.get("promotiondescription") or None
                end_raw = pf.get("promotionenddatetime")
                if not end_raw and pf.get("promotionenddate"):
                    end_hr = pf.get("promotionendhour") or "23:59:00"
                    end_raw = f"{pf['promotionenddate']} {end_hr}"
                ends_at = parse_israel_timestamp(end_raw)

                club_vals: list[str] = []
                if pf.get("clubid"):
                    club_vals.append(normalize_club_id(pf["clubid"]))
                else:
                    for c_el in elem.iter():
                        if isinstance(c_el.tag, str) and c_el.tag.lower() == "clubid" and (c_el.text or "").strip():
                            club_vals.append(normalize_club_id(c_el.text))
                if not club_vals or "0" in club_vals:
                    club_id = "0"
                else:
                    club_id = club_vals[0]

                item_elems = [
                    it
                    for it in elem.iter()
                    if isinstance(it.tag, str)
                    and it.tag.lower() in ("promotionitem", "item")
                    and it.getparent() is not None
                    and isinstance(it.getparent().tag, str)
                    and it.getparent().tag.lower() == "promotionitems"
                ]
                for it in item_elems:
                    rows_read += 1
                    it_f = _ci_children(it)
                    bc = normalize_barcode(it_f.get("itemcode"), it_f.get("bisweighted") or "0")
                    if bc.barcode is None:
                        rows_rejected += 1
                        if bc.rejected_reason == "weighted":
                            rej_weighted += 1
                        elif bc.rejected_reason == "invalid_check_digit":
                            rej_invalid_cd += 1
                        else:
                            rej_short += 1
                        continue
                    if bc.invalid_ean13_check:
                        invalid_ean13_count += 1
                    flags[(bc.barcode, promo_id)] = ParsedPromoFlag(
                        barcode=bc.barcode,
                        promo_id=promo_id,
                        club_id=club_id,
                        description=desc,
                        ends_at=ends_at,
                    )

            elem.clear()

    recover_errs = len(ctx.error_log)
    return ParsedPromoFile(
        chain_id=chain_id,
        sub_chain_id=sub_chain_id,
        store_code=store_code,
        rows_read=rows_read,
        rows_loaded=len(flags),
        rows_rejected=rows_rejected,
        invalid_ean13_check_count=invalid_ean13_count,
        rejected_weighted_count=rej_weighted,
        rejected_short_code_count=rej_short,
        rejected_invalid_check_digit_count=rej_invalid_cd,
        rejected_nonpositive_price_count=0,
        flags=flags,
        recover_errors=recover_errs,
    )
