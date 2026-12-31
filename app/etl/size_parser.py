"""Deterministic package size parser & cross-chain size/name resolution (SPEC v2.3 Sections 5.2 & 5.3).

Rules enforced:
1. Structured XML fields: use `UnitQty`, falling back to `UnitOfMeasure` when `UnitQty` is `'לא ידוע'` or empty,
   when units map unambiguously to `g`, `kg`, `ml`, `L`, or `unit`.
2. When `UnitQty` is `'יחידות'` (unit family) and `Quantity == 0`, set `pack_count = 1`, `normalized_amount = 1.00`,
   `normalized_unit = 'unit'`.
3. Name regex (`NAME_REGEX`): extract total net weight/volume and multipack counts from Hebrew/English product names
   (e.g., `4X140ג`, `6*1.5 ליטר`, `500 גרם`, `1.5 ל׳`, `12 יח'`). Always run the name regex on `unit`-resolved items
   too so explicit weights/volumes or multipacks refine a generic `1 יחידות` XML value.
4. All sizes converted to base units (`g`, `ml`, `unit`) rounded consistently to 2 decimals.
   `normalized_amount` = total net content of the whole package; `pack_count` = consumer units
   (for `unit`, `normalized_amount == pack_count`).
5. Product-level cross-chain resolution: majority vote across chain observations, preferring `g`/`ml` over `unit`
   (and non-truncating chains for `display_name`). Contradictory `g`/`ml` sizes or incompatible non-`unit` units
   with no strict majority (> 50%) set `size_conflict = TRUE`. Unparseable items set `normalized_amount = NULL`,
   `size_source = 'NONE'`.
"""
from __future__ import annotations

import collections
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

_QUOTES_RE = re.compile(r"[\"'׳״`’“”]")

_WT_UNIT_PAT = (
    r"(?:ק[\"'״׳]?ג|קג|קילוגרמים|קילוגרם|קילו"
    r"|גרמים|גרם|גר['׳]?|ג['׳]?(?!ל)"
    r"|מ[\"'״׳]?ל|מל|מיליליטרים|מיליליטר"
    r"|ליטרים|ליטר|ל['׳]?(?!ב)"
    r"|(?i:kilograms|kilogram|kgs|kg|grams|gram|gr|gm|g|milliliters|millilitres|ml|liters|litres|liter|litre|ltr|lt))"
)

# Multipack regexes on Hebrew/English product names: e.g. "4X140ג", "6*1.5 ליטר", "500*12 מ\"ל", "6x330ml"
_MULTIPACK_WT_RE = re.compile(
    rf"(?<![/\d.\-–])(\d+(?:\.\d+)?)\s*[*xX×]\s*(\d+(?:\.\d+)?)\s*({_WT_UNIT_PAT})(?![a-zA-Zא-ת])(?!\s*חלבון)"
)
# Reversed multipack with unit before multiplier: e.g. "140 גרם * 4", "1.5 ליטר X 6", "330ml x 6"
_MULTIPACK_WT_REV_RE = re.compile(
    rf"(?<![/\d.\-–])(\d+(?:\.\d+)?)\s*({_WT_UNIT_PAT})(?![a-zA-Zא-ת])\s*[*xX×]\s*(\d{{1,2}})(?![\d.a-zA-Zא-ת])"
)
# Unitless multipack expression verified against XML total weight/volume: e.g. "סאן בנדטו6*1.5" with XML 9L
_UNITLESS_MULTI_RE = re.compile(
    r"(?<![/\d.\-–])(\d+(?:\.\d+)?)\s*[*xX×]\s*(\d+(?:\.\d+)?)(?![\d.a-zA-Zא-ת])"
)
# Single size in name: e.g. "500 גרם", "1.5 ליטר", "1.5 ל׳", "750 מ\"ל", "500g"
# Excludes "20 גרם חלבון", "ל-100 גרם", and diaper baby-weight ranges like "5-7 קילו" / "עד 6 קילו"
_SINGLE_WT_RE = re.compile(
    rf"(?<!עד\s)(?<!עד)(?<!ל-)(?<![/\d.\-–])(\d+(?:\.\d+)?)\s*({_WT_UNIT_PAT})(?![a-zA-Zא-ת])(?!\s*חלבון)"
)
# Unit count in name: e.g. "12 יח'", "30 יחידות", "5יח", "12 pcs", "24 units"
_UNIT_COUNT_RE = re.compile(
    r"(?<![/\d.\-–])(\d{1,3})\s*(?:יח['׳]?|יחידות|יחידה|(?i:units|unit|pcs|pc))(?![a-zA-Zא-ת])"
)
_LENGTH_ONLY_UNITS = ("מטרים", "מטר", 'ס"מ', "סנטימטר")


@dataclass(frozen=True)
class SizeResult:
    normalized_amount: Decimal | None
    normalized_unit: str | None
    pack_count: int
    size_source: str  # XML_FIELDS / NAME_REGEX / NONE


def unit_token_to_base(token: str) -> tuple[str, Decimal] | None:
    t = _QUOTES_RE.sub("", (token or "").strip().lower()).replace(" ", "").replace(".", "")
    if not t or t in ("לאידוע", "unknown"):
        return None
    if t in ("גרם", "גרמים", "גר", "ג", "gr", "gm", "g", "gram", "grams"):
        return "g", Decimal("1")
    if t in ("קג", "קילוגרם", "קילוגרמים", "קילו", "kg", "kgs", "kilogram", "kilograms"):
        return "g", Decimal("1000")
    if t in ("מל", "מיליליטר", "מיליליטרים", "ml", "milliliter", "millilitre", "milliliters", "millilitres"):
        return "ml", Decimal("1")
    if t in ("ליטר", "ליטרים", "ל", "lt", "l", "ltr", "liter", "litre", "liters", "litres"):
        return "ml", Decimal("1000")
    if t in ("יחידה", "יחידות", "יח", "unit", "units", "pcs", "pc"):
        return "unit", Decimal("1")
    return None


def uom_family_to_base(uom: str | None) -> tuple[str, Decimal] | None:
    raw = (uom or "").strip()
    if not raw or "לא ידוע" in raw:
        return None
    stripped = re.sub(r"\d+(?:\.\d+)?", "", raw).strip()
    return unit_token_to_base(stripped)


def _split_multipack_operands(
    op1_str: str,
    op2_str: str,
    factor: Decimal,
) -> tuple[int, Decimal] | None:
    """Disambiguate `(pack_count, per_unit_amount)` in `<op1> * <op2> <unit>` (e.g. `4X140ג` vs `500*12 מ"ל`)."""
    try:
        d1 = Decimal(op1_str)
        d2 = Decimal(op2_str)
    except InvalidOperation:
        return None
    if d1 <= 0 or d2 <= 0:
        return None

    is_int1 = "." not in op1_str and d1 == d1.to_integral_value()
    is_int2 = "." not in op2_str and d2 == d2.to_integral_value()

    if is_int1 and not is_int2:
        cnt = int(d1)
        return (cnt, d2) if 1 <= cnt <= 99 else None
    if is_int2 and not is_int1:
        cnt = int(d2)
        return (cnt, d1) if 1 <= cnt <= 99 else None
    if is_int1 and is_int2:
        i1, i2 = int(d1), int(d2)
        # In RTL strings chains often write "500*12 מ\"ל" (<grams_or_ml>*<pack_count>)
        if factor == Decimal("1") and i1 >= 25 and 2 <= i2 <= 48 and i1 > i2:
            return i2, d1
        if 1 <= i1 <= 99:
            return i1, d2
    return None


def extract_size_from_name(item_name: str | None) -> SizeResult | None:
    if not item_name:
        return None
    txt = item_name.strip()
    m_multi = _MULTIPACK_WT_RE.search(txt)
    if m_multi:
        base = unit_token_to_base(m_multi.group(3))
        if base and base[0] in ("g", "ml"):
            split = _split_multipack_operands(m_multi.group(1), m_multi.group(2), base[1])
            if split is not None:
                count, per_unit = split
                total = (Decimal(count) * per_unit * base[1]).quantize(Decimal("0.01"))
                return SizeResult(total, base[0], count, "NAME_REGEX")

    m_rev = _MULTIPACK_WT_REV_RE.search(txt)
    if m_rev:
        per_unit = Decimal(m_rev.group(1))
        base = unit_token_to_base(m_rev.group(2))
        count = int(m_rev.group(3))
        if count > 0 and per_unit > 0 and base and base[0] in ("g", "ml"):
            total = (Decimal(count) * per_unit * base[1]).quantize(Decimal("0.01"))
            return SizeResult(total, base[0], count, "NAME_REGEX")

    m_single = _SINGLE_WT_RE.search(txt)
    if m_single:
        amt = Decimal(m_single.group(1))
        base = unit_token_to_base(m_single.group(2))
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
    """Apply SPEC v2.3 Section 5.3 deterministic package size extraction on a single observation."""
    qty_val: Decimal | None = None
    if quantity_raw is not None and str(quantity_raw).strip() != "":
        try:
            parsed_qty = Decimal(str(quantity_raw).strip())
            if parsed_qty.is_finite():
                qty_val = parsed_qty
        except InvalidOperation:
            qty_val = None

    uq_base = unit_token_to_base(unit_qty_raw or "")
    if uq_base is None and ((unit_qty_raw or "").strip() in ("", "לא ידוע")):
        uq_base = uom_family_to_base(uom_raw)

    xml_res: SizeResult | None = None
    if uq_base is not None:
        unit_name, factor = uq_base
        if unit_name == "unit" and qty_val is not None and qty_val == 0:
            xml_res = SizeResult(Decimal("1.00"), "unit", 1, "XML_FIELDS")
        elif qty_val is not None and qty_val > 0:
            if unit_name == "unit":
                pack = max(1, int(round(qty_val)))
                # SPEC Section 5.3: for `unit`, normalized_amount == pack_count
                total = Decimal(pack).quantize(Decimal("0.01"))
                xml_res = SizeResult(total, "unit", pack, "XML_FIELDS")
            else:
                total = (qty_val * factor).quantize(Decimal("0.01"))
                xml_res = SizeResult(total, unit_name, 1, "XML_FIELDS")

    # SPEC v2.3: still run name regex on unit-resolved items (and when XML is unresolved),
    # except on length-measured goods (מטרים/מטר) where truncated '48 ג[ליל]' is rolls, not grams!
    raw_unit_hint = f"{unit_qty_raw or ''} {uom_raw or ''}"
    is_length_measured = any(lu in raw_unit_hint for lu in _LENGTH_ONLY_UNITS)

    if xml_res is None or xml_res.normalized_unit == "unit":
        if not is_length_measured:
            rx_res = extract_size_from_name(item_name)
            if rx_res is not None:
                return rx_res
        elif item_name:
            # On meter-labeled paper goods, allow only explicit unit counts (e.g. "6 יח'"), never g/ml
            m_u = _UNIT_COUNT_RE.search(item_name)
            if m_u and int(m_u.group(1)) > 0:
                cnt = int(m_u.group(1))
                return SizeResult(Decimal(cnt).quantize(Decimal("0.01")), "unit", cnt, "NAME_REGEX")
        if xml_res is not None:
            return xml_res
        return SizeResult(None, None, 1, "NONE")

    # Even when XML resolved g/ml, capture multipack count from name if explicitly stated
    if item_name:
        has_explicit_mult = bool(_MULTIPACK_WT_RE.search(item_name) or _MULTIPACK_WT_REV_RE.search(item_name))
        rx_res = extract_size_from_name(item_name)
        if rx_res is not None and rx_res.pack_count > 1:
            if (
                rx_res.normalized_unit == xml_res.normalized_unit
                and rx_res.normalized_amount is not None
                and xml_res.normalized_amount is not None
            ):
                single_from_rx = (rx_res.normalized_amount / Decimal(rx_res.pack_count)).quantize(Decimal("0.01"))
                # Multiply XML single-unit weight ONLY when name explicitly multiplies ("4*140ג")
                # OR when single_from_rx is a classic single can/bar (<=250g) rather than total bag weight ("טורטיות 10 יח 700גרם")
                should_multiply = xml_res.normalized_amount == single_from_rx and (
                    has_explicit_mult or single_from_rx <= Decimal("250.00")
                )
                total_amt = rx_res.normalized_amount if should_multiply else xml_res.normalized_amount
                eff_pack = (
                    rx_res.pack_count
                    if (total_amt == rx_res.normalized_amount or not has_explicit_mult)
                    else 1
                )
                return SizeResult(total_amt, xml_res.normalized_unit, eff_pack, xml_res.size_source)
            return SizeResult(xml_res.normalized_amount, xml_res.normalized_unit, rx_res.pack_count, xml_res.size_source)

        # Check unitless "6*1.5" / "6*500" / "140*2" when product matches XML total g/ml
        m_ul = _UNITLESS_MULTI_RE.search(item_name)
        if m_ul and xml_res.normalized_amount is not None:
            for f in (Decimal("1"), Decimal("1000")):
                sp = _split_multipack_operands(m_ul.group(1), m_ul.group(2), f)
                if sp is not None:
                    cnt, per_u = sp
                    prod_amt = (Decimal(cnt) * per_u * f).quantize(Decimal("0.01"))
                    if cnt > 1 and abs(prod_amt - xml_res.normalized_amount) <= xml_res.normalized_amount * Decimal("0.02"):
                        return SizeResult(xml_res.normalized_amount, xml_res.normalized_unit, cnt, xml_res.size_source)
    return xml_res


def resolve_product_size_and_name(
    observations: list[dict[str, object]],
    non_truncating_chain_ids: set[str],
    clean_name_fn,
) -> dict[str, object]:
    """Resolve canonical `display_name` and cross-chain package size per SPEC v2.3 Sections 5.2 & 5.3."""
    non_trunc = [
        o for o in observations if str(o.get("chain_id")) in non_truncating_chain_ids and o.get("raw_name")
    ]
    pool = non_trunc if non_trunc else [o for o in observations if o.get("raw_name")]
    name_counts = collections.Counter(
        clean_name_fn(str(o["raw_name"]))
        for o in pool
        if clean_name_fn(str(o["raw_name"]))
    )
    if name_counts:
        display_name = max(name_counts.items(), key=lambda kv: (kv[1], len(kv[0]), kv[0]))[0]
    else:
        display_name = ""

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
        # Find all maximal 2%-tolerance clusters per unit on deterministically sorted observations
        # so resolution and size_conflict are strictly invariant to input/chain order.
        clusters: list[list[SizeResult]] = []
        for unit in sorted({s.normalized_unit for s in gml if s.normalized_unit is not None}):
            unit_items = sorted(
                (s for s in gml if s.normalized_unit == unit),
                key=lambda x: (x.normalized_amount or Decimal(0), x.pack_count, x.size_source),
            )
            n = len(unit_items)
            right = 0
            prev_right = -1
            for left in range(n):
                if right < left:
                    right = left
                lo = unit_items[left].normalized_amount or Decimal(0)
                limit = lo * Decimal("1.02")
                while right + 1 < n and (unit_items[right + 1].normalized_amount or Decimal(0)) <= limit:
                    right += 1
                if right > prev_right:
                    clusters.append(unit_items[left : right + 1])
                    prev_right = right

        clusters.sort(
            key=lambda c: (
                -len(c),
                -max(x.pack_count for x in c),
                -(c[len(c) // 2].normalized_amount or Decimal(0)),
                c[len(c) // 2].normalized_unit or "",
                c[len(c) // 2].size_source,
            )
        )
        best = clusters[0]
        chosen = best[len(best) // 2]
        best_pack = max(x.pack_count for x in best)
        # SPEC Section 5.3: contradictory g/ml sizes or incompatible non-unit units with NO strict majority (<= 50%)
        # or tied equally large distinct tolerance clusters set size_conflict = True.
        has_tied_max_cluster = len(clusters) > 1 and len(clusters[1]) == len(best)
        is_conflict = (len(best) * 2 <= len(gml)) or has_tied_max_cluster
        return {
            "display_name": display_name,
            "normalized_amount": chosen.normalized_amount,
            "normalized_unit": chosen.normalized_unit,
            "pack_count": best_pack,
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
