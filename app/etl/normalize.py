from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from app.etl.size_parser import (
    SizeResult,
    extract_package_size,
    resolve_product_size_and_name,
)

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


@dataclass(frozen=True)
class BarcodeResult:
    barcode: str | None
    invalid_ean13_check: bool = False
    rejected_reason: str | None = None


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


def resolve_product_canonical(
    observations: list[dict[str, object]],
) -> dict[str, object]:
    """Resolve canonical display_name and size across chains per SPEC v2.3 Sections 5.2 & 5.3."""
    return resolve_product_size_and_name(
        observations=observations,
        non_truncating_chain_ids=NON_TRUNCATING_CHAIN_IDS,
        clean_name_fn=strip_promo_markers,
    )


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

__all__ = [
    "BarcodeResult",
    "CHAINS_REGISTRY",
    "CHAIN_ID_TO_NAME_HE",
    "ISRAEL_TZ",
    "NON_TRUNCATING_CHAIN_IDS",
    "SUSPECT_NAME_JACCARD_MIN",
    "SizeResult",
    "V1_ACTIVE_CHAINS",
    "cross_chain_token_jaccard",
    "ean13_check_digit_ok",
    "extract_package_size",
    "is_suspect_price_mismatch",
    "normalize_barcode",
    "normalize_search_text",
    "normalize_store_code",
    "parse_filename_published_at",
    "parse_israel_timestamp",
    "resolve_product_canonical",
    "strip_promo_markers",
]
