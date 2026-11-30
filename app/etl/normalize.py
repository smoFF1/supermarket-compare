from __future__ import annotations

import collections
import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

ISRAEL_TZ = ZoneInfo("Asia/Jerusalem")

# Known chains registry (v1 publish_cadence_hours = 24 per SPEC v2.3)
CHAINS_REGISTRY: dict[str, dict[str, object]] = {
    "RAMI_LEVY": {
        "chain_id": "7290058140886",
        "name_he": "רמי לוי שיווק השקמה",
        "scraper_key": "RAMI_LEVY",
        "publish_cadence_hours": 24,
        "truncates_names": True,
    },
    "YOHANANOF": {
        "chain_id": "7290803800003",
        "name_he": "יוחננוף",
        "scraper_key": "YOHANANOF",
        "publish_cadence_hours": 24,
        "truncates_names": True,
    },
    "SHUFERSAL": {
        "chain_id": "7290027600007",
        "name_he": "שופרסל",
        "scraper_key": "SHUFERSAL",
        "publish_cadence_hours": 24,
        "truncates_names": False,
    },
    "VICTORY_NEW_SOURCE": {
        "chain_id": "7290696200003",
        "name_he": "ויקטורי",
        "scraper_key": "VICTORY_NEW_SOURCE",
        "publish_cadence_hours": 24,
        "truncates_names": False,
    },
    "OSHER_AD": {
        "chain_id": "7290103152017",
        "name_he": "אושר עד",
        "scraper_key": "OSHER_AD",
        "publish_cadence_hours": 24,
        "truncates_names": True,
    },
}

# Approved v1 chains per owner decision
V1_ACTIVE_CHAINS: tuple[str, ...] = ("RAMI_LEVY", "YOHANANOF", "SHUFERSAL")

CHAIN_ID_TO_NAME_HE: dict[str, str] = {
    str(v["chain_id"]): str(v["name_he"]) for v in CHAINS_REGISTRY.values()
}

NON_TRUNCATING_CHAIN_IDS = {
    str(v["chain_id"]) for v in CHAINS_REGISTRY.values() if not v["truncates_names"]
}

_NIQQUD_RE = re.compile(r"[\u0591-\u05C7]")
_QUOTES_RE = re.compile(r"[\"'׳״`’“”]")
_SEPARATORS_RE = re.compile(r"[\-–—_,./\\()*+\[\]{}:;!?]+")
_WS_RE = re.compile(r"\s+")
_PROMO_MARKER_RE = re.compile(
    r"(?:\*+\s*מבצע\s*\*+|\*+\s*מבצע(?!\S)|(?<!\S)מבצע\s*\*+|\[מבצע\]|\(מבצע\)|(?<!\S)מבצע\s*[:\-–!]+)"
)
_INTERNAL_OR_ISSN_BARCODE_RE = re.compile(r"^(?:729000000\d{4}|977\d*)$")
SUSPECT_NAME_JACCARD_MIN = 0.35

_DT_FORMATS = (
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%Y-%m-%d",
    "%Y%m%d%H%M%S",
    "%Y%m%d",
)

_FNAME_TS_RE = re.compile(r"-(\d{8})(?:\d{6})?(?:-?(\d{3,6}))?(?=\D|$)")

# Multipack regexes on Hebrew product names: e.g. "4X140ג", "6*330 מ\"ל", "4 * 100 גרם"
_MULTIPACK_WT_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*[*xX×]\s*(\d+(?:\.\d+)?)\s*(ק\"?ג|קג|קילוגרם|גרם|גר|ג(?!ל)|מ\"?ל|מל|מיליליטר|ליטר|ל(?!ב))(?=\s|$|[^א-ת])"
)
# Single size in name: e.g. "500 גרם", "1.5 ליטר", "750 מ\"ל", "1 ק\"ג"
_SINGLE_WT_RE = re.compile(
    r"(?<!\d)(\d+(?:\.\d+)?)\s*(ק\"?ג|קג|קילוגרם|גרם|גר|ג(?!ל)|מ\"?ל|מל|מיליליטר|ליטר|ל['׳]?)(?=\s|$|[^א-ת])"
)
# Unit count in name: e.g. "30 יח'", "5יח", "12 ביצים"
_UNIT_COUNT_RE = re.compile(r"(?<!\d)(\d{1,3})\s*(?:יח['׳]?|יחידות)(?=\s|$|[^א-ת])")


@dataclass(frozen=True)
class BarcodeResult:
    barcode: str | None
    invalid_ean13_check: bool = False
    rejected_reason: str | None = None


@dataclass(frozen=True)
class SizeResult:
    normalized_amount: Decimal | None
    normalized_unit: str | None
    pack_count: int
    size_source: str  # XML_FIELDS / NAME_REGEX / NONE


def normalize_store_code(raw: str | None) -> str:
    s = (raw or "").strip()
    if not s:
        return "0"
    return s.lstrip("0") or "0"


def ean13_check_digit_ok(code: str) -> bool:
    if len(code) != 13 or not code.isdigit():
        return False
    total = sum(int(ch) * (3 if idx % 2 else 1) for idx, ch in enumerate(code[:12]))
    return (10 - (total % 10)) % 10 == int(code[12])


def normalize_barcode(raw_code: str | None, is_weighted_raw: str | None) -> BarcodeResult:
    """Apply SPEC v2.3 Section 5.2 barcode normalization rules."""
    w = (is_weighted_raw or "0").strip()
    if w != "0":
        return BarcodeResult(None, False, "weighted")

    code = (raw_code or "").strip()
    if not code or not code.isdigit() or not code.lstrip("0"):
        return BarcodeResult(None, False, "short_internal_code")

    length = len(code)
    if length == 13:
        valid_cd = ean13_check_digit_ok(code)
        return BarcodeResult(code, invalid_ean13_check=not valid_cd)
    if 10 <= length <= 12:
        padded = code.zfill(13)
        if ean13_check_digit_ok(padded):
            return BarcodeResult(padded, invalid_ean13_check=False)
        return BarcodeResult(None, False, "invalid_check_digit")
    if length == 8:
        return BarcodeResult(code, invalid_ean13_check=False)

    return BarcodeResult(None, False, "short_internal_code")


def strip_promo_markers(text: str | None) -> str:
    """Strip leading/inline promo markers such as `*מבצע*` or `מבצע:` while preserving real words."""
    if not text:
        return ""
    cleaned = _PROMO_MARKER_RE.sub(" ", text)
    cleaned = re.sub(r"^[\s\-–:|*]+", "", cleaned)
    cleaned = _WS_RE.sub(" ", cleaned).strip()
    return cleaned if cleaned else text.strip()


def normalize_search_text(
    name: str | None,
    manufacturer: str | None = None,
    brand: str | None = None,
    category_he: str | None = None,
) -> str:
    """Apply SPEC v2.3 Section 6 text normalization (after stripping promo markers from name)."""
    clean_name = strip_promo_markers(name) if name else None
    parts = [p for p in (clean_name, manufacturer, brand, category_he) if p]
    combined = " ".join(parts)
    combined = _NIQQUD_RE.sub("", combined)
    combined = _QUOTES_RE.sub("", combined)
    combined = _SEPARATORS_RE.sub(" ", combined)
    combined = combined.lower()
    return _WS_RE.sub(" ", combined).strip()


def cross_chain_token_jaccard(raw_names: list[str]) -> float:
    """Return mean pairwise normalized token Jaccard across per-chain raw product names."""
    token_sets = [
        set(normalize_search_text(n).split())
        for n in raw_names
        if n and normalize_search_text(n)
    ]
    if len(token_sets) < 2:
        return 1.0
    scores: list[float] = []
    for i in range(len(token_sets)):
        for j in range(i + 1, len(token_sets)):
            union = token_sets[i] | token_sets[j]
            scores.append((len(token_sets[i] & token_sets[j]) / len(union)) if union else 0.0)
    return sum(scores) / len(scores)


def is_suspect_price_mismatch(barcode: str, raw_names: list[str]) -> bool:
    """For a product with `price_ratio_suspect=True` (ratio > 2.5), return True only when it
    also looks like a barcode/pack mismatch (`^729000000\\d{4}$`, `^977`, or token Jaccard < 0.35)."""
    bc = barcode.strip()
    if _INTERNAL_OR_ISSN_BARCODE_RE.match(bc):
        return True
    return cross_chain_token_jaccard(raw_names) < SUSPECT_NAME_JACCARD_MIN


def _unit_token_to_base(token: str) -> tuple[str, Decimal] | None:
    t = _QUOTES_RE.sub("", (token or "").strip().lower()).replace(" ", "").replace(".", "")
    if not t or t in ("לאידוע", "unknown"):
        return None
    if t in ("גרם", "גרמים", "גר", "ג", "gr", "g"):
        return "g", Decimal("1")
    if t in ("קג", "קילוגרם", "קילוגרמים", "קילו", "kg"):
        return "g", Decimal("1000")
    if t in ("מל", "מיליליטר", "מיליליטרים", "ml"):
        return "ml", Decimal("1")
    if t in ("ליטר", "ליטרים", "ל", "lt", "l", "ltr"):
        return "ml", Decimal("1000")
    if t in ("יחידה", "יחידות", "יח", "unit", "units"):
        return "unit", Decimal("1")
    return None


def _uom_family_to_base(uom: str | None) -> tuple[str, Decimal] | None:
    raw = (uom or "").strip()
    if not raw or "לא ידוע" in raw:
        return None
    stripped = re.sub(r"\d+(?:\.\d+)?", "", raw).strip()
    return _unit_token_to_base(stripped)


def _extract_from_name_regex(item_name: str | None) -> SizeResult | None:
    if not item_name:
        return None
    txt = item_name.strip()
    m_multi = _MULTIPACK_WT_RE.search(txt)
    if m_multi:
        count = int(m_multi.group(1))
        per_unit = Decimal(m_multi.group(2))
        base = _unit_token_to_base(m_multi.group(3))
        if count > 0 and per_unit > 0 and base and base[0] in ("g", "ml"):
            total = (Decimal(count) * per_unit * base[1]).quantize(Decimal("0.01"))
            return SizeResult(total, base[0], count, "NAME_REGEX")

    m_single = _SINGLE_WT_RE.search(txt)
    if m_single:
        amt = Decimal(m_single.group(1))
        base = _unit_token_to_base(m_single.group(2))
        if amt > 0 and base and base[0] in ("g", "ml"):
            u_cnt = _UNIT_COUNT_RE.search(txt)
            pack_count = int(u_cnt.group(1)) if u_cnt and int(u_cnt.group(1)) > 0 else 1
            # SPEC Section 5.3: normalized_amount = total package content (unit count x single size)
            total = (Decimal(pack_count) * amt * base[1]).quantize(Decimal("0.01"))
            return SizeResult(total, base[0], pack_count, "NAME_REGEX")

    m_units = _UNIT_COUNT_RE.search(txt)
    if m_units:
        cnt = int(m_units.group(1))
        if cnt > 0:
            return SizeResult(Decimal(cnt).quantize(Decimal("0.01")), "unit", cnt, "NAME_REGEX")

    return None


def extract_package_size(
    quantity_raw: str | None,
    unit_qty_raw: str | None,
    uom_raw: str | None,
    item_name: str | None,
) -> SizeResult:
    """Apply SPEC v2.3 Section 5.3 deterministic package size extraction."""
    qty_val: Decimal | None = None
    if quantity_raw is not None and quantity_raw.strip() != "":
        try:
            qty_val = Decimal(quantity_raw.strip())
        except InvalidOperation:
            qty_val = None

    uq_base = _unit_token_to_base(unit_qty_raw or "")
    if uq_base is None and ((unit_qty_raw or "").strip() in ("", "לא ידוע")):
        uq_base = _uom_family_to_base(uom_raw)

    xml_res: SizeResult | None = None
    if uq_base is not None:
        unit_name, factor = uq_base
        if unit_name == "unit" and qty_val is not None and qty_val == 0:
            xml_res = SizeResult(Decimal("1.00"), "unit", 1, "XML_FIELDS")
        elif qty_val is not None and qty_val > 0:
            total = (qty_val * factor).quantize(Decimal("0.01"))
            pack = int(round(qty_val)) if unit_name == "unit" and qty_val >= 1 else 1
            xml_res = SizeResult(total, unit_name, max(pack, 1), "XML_FIELDS")

    # SPEC v2.3: still run name regex on unit-resolved items (and when XML is unresolved)
    if xml_res is None or xml_res.normalized_unit == "unit":
        rx_res = _extract_from_name_regex(item_name)
        if rx_res is not None:
            return rx_res
        if xml_res is not None:
            return xml_res
        return SizeResult(None, None, 1, "NONE")

    # Even when XML resolved g/ml, capture multipack count from name if explicitly stated
    if item_name:
        m_multi = _MULTIPACK_WT_RE.search(item_name)
        if m_multi and int(m_multi.group(1)) > 1:
            cnt = int(m_multi.group(1))
            per_unit = Decimal(m_multi.group(2))
            m_base = _unit_token_to_base(m_multi.group(3))
            if (
                m_base
                and m_base[0] == xml_res.normalized_unit
                and xml_res.normalized_amount is not None
            ):
                single_amt = (per_unit * m_base[1]).quantize(Decimal("0.01"))
                # If XML reported the single-unit weight instead of the multipack total, multiply by pack_count
                total_amt = (
                    (Decimal(cnt) * single_amt).quantize(Decimal("0.01"))
                    if xml_res.normalized_amount == single_amt
                    else xml_res.normalized_amount
                )
                return SizeResult(total_amt, xml_res.normalized_unit, cnt, xml_res.size_source)
            return SizeResult(
                xml_res.normalized_amount,
                xml_res.normalized_unit,
                cnt,
                xml_res.size_source,
            )

        rx_res = _extract_from_name_regex(item_name)
        if (
            rx_res is not None
            and rx_res.pack_count > 1
            and rx_res.normalized_unit == xml_res.normalized_unit
            and rx_res.normalized_amount is not None
            and xml_res.normalized_amount is not None
        ):
            single_from_rx = (rx_res.normalized_amount / Decimal(rx_res.pack_count)).quantize(Decimal("0.01"))
            total_amt = (
                rx_res.normalized_amount
                if xml_res.normalized_amount == single_from_rx
                else xml_res.normalized_amount
            )
            return SizeResult(total_amt, xml_res.normalized_unit, rx_res.pack_count, xml_res.size_source)
    return xml_res


def resolve_product_canonical(
    observations: list[dict[str, object]],
) -> dict[str, object]:
    """Resolve canonical display_name and size across chains per SPEC v2.3 Sections 5.2 & 5.3."""
    # 1. Canonical display_name: prefer non-truncating chains (SPEC v2.3), majority vote, longest string, lexical tie-break
    non_trunc = [o for o in observations if str(o["chain_id"]) in NON_TRUNCATING_CHAIN_IDS and o.get("raw_name")]
    pool = non_trunc if non_trunc else [o for o in observations if o.get("raw_name")]
    name_counts = collections.Counter(
        strip_promo_markers(str(o["raw_name"]))
        for o in pool
        if strip_promo_markers(str(o["raw_name"]))
    )
    if name_counts:
        display_name = max(name_counts.items(), key=lambda kv: (kv[1], len(kv[0]), kv[0]))[0]
    else:
        display_name = ""

    # 2. Size majority vote across observations (prefer g/ml over unit; detect size_conflict; deterministic median representative)
    parsed_sizes: list[SizeResult] = []
    for o in sorted(observations, key=lambda x: str(x.get("chain_id") or "")):
        q_str = str(o["quantity"]) if o.get("quantity") is not None else ""
        sz = extract_package_size(
            q_str,
            str(o.get("unit_qty") or ""),
            str(o.get("unit_of_measure") or ""),
            str(o.get("raw_name") or ""),
        )
        if sz.normalized_unit is not None and sz.normalized_amount is not None:
            parsed_sizes.append(sz)

    gml = [s for s in parsed_sizes if s.normalized_unit in ("g", "ml")]
    candidates = gml if gml else parsed_sizes
    if not candidates:
        return {
            "display_name": display_name,
            "normalized_amount": None,
            "normalized_unit": None,
            "pack_count": 1,
            "size_source": "NONE",
            "size_conflict": False,
        }

    if gml:
        # Bucket g/ml sizes within 2% tolerance
        buckets: list[list[SizeResult]] = []
        for s in gml:
            placed = False
            for b in buckets:
                ref = b[0]
                if ref.normalized_unit == s.normalized_unit and ref.normalized_amount and s.normalized_amount:
                    hi = max(ref.normalized_amount, s.normalized_amount)
                    lo = min(ref.normalized_amount, s.normalized_amount)
                    if hi <= lo * Decimal("1.02"):
                        b.append(s)
                        placed = True
                        break
            if not placed:
                buckets.append([s])

        for b in buckets:
            b.sort(key=lambda x: (x.normalized_amount or Decimal(0), x.pack_count, x.size_source))

        buckets.sort(
            key=lambda b: (
                -len(b),
                -max(x.pack_count for x in b),
                -(b[len(b) // 2].normalized_amount or Decimal(0)),
                b[len(b) // 2].normalized_unit or "",
            )
        )
        chosen = buckets[0][len(buckets[0]) // 2]
        is_conflict = len(buckets) > 1 and len(buckets[0]) == len(buckets[1])
        return {
            "display_name": display_name,
            "normalized_amount": chosen.normalized_amount,
            "normalized_unit": chosen.normalized_unit,
            "pack_count": chosen.pack_count,
            "size_source": chosen.size_source,
            "size_conflict": is_conflict,
        }

    # Unit-only candidates
    unit_counts = collections.Counter((s.normalized_amount, s.pack_count, s.size_source) for s in candidates)
    (amt, pcnt, src), _ = max(
        unit_counts.items(),
        key=lambda kv: (kv[1], kv[0][1], kv[0][0] or Decimal(0), kv[0][2]),
    )
    return {
        "display_name": display_name,
        "normalized_amount": amt,
        "normalized_unit": "unit",
        "pack_count": pcnt,
        "size_source": src,
        "size_conflict": False,
    }


def parse_israel_timestamp(raw_ts: str | None) -> dt.datetime | None:
    if not raw_ts:
        return None
    s = re.sub(r"\.\d+$", "", raw_ts.strip())
    if s.endswith("Z") or re.search(r"[+-]\d{2}:\d{2}$", s):
        try:
            return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(dt.timezone.utc)
        except ValueError:
            s = re.sub(r"(Z|[+-]\d{2}:\d{2})$", "", s)
    for fmt in _DT_FORMATS:
        try:
            naive = dt.datetime.strptime(s, fmt)
            return naive.replace(tzinfo=ISRAEL_TZ).astimezone(dt.timezone.utc)
        except ValueError:
            continue
    return None


def parse_filename_published_at(file_name: str) -> dt.datetime | None:
    m = _FNAME_TS_RE.search(file_name)
    if not m:
        return None
    date_s, time_s = m.group(1), m.group(2)
    if time_s and len(time_s) == 3:
        time_s = time_s + "0"
    if time_s and len(time_s) in (4, 6):
        fmt = "%Y%m%d%H%M%S" if len(time_s) == 6 else "%Y%m%d%H%M"
        try:
            naive = dt.datetime.strptime(date_s + time_s, fmt)
            return naive.replace(tzinfo=ISRAEL_TZ).astimezone(dt.timezone.utc)
        except ValueError:
            pass
    try:
        naive = dt.datetime.strptime(date_s, "%Y%m%d")
        return naive.replace(tzinfo=ISRAEL_TZ).astimezone(dt.timezone.utc)
    except ValueError:
        return None
