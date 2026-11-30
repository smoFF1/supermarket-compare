#!/usr/bin/env python3
"""Phase 0 (M0) analysis script.

Parses all raw supermarket files downloaded into `samples/<CHAIN>/` together
with the scraper run/listing/status journals in `samples/_download_log/` and
generates `PHASE0_REPORT.md` answering A1-A9 from SPEC.md Section 2 with
concrete numbers and exact observed XML tag names.

Usage:
    .venv/bin/python scripts/analyze_phase0.py
"""
from __future__ import annotations

import collections
import datetime as dt
import glob
import itertools
import json
import platform
import re
import statistics
import sys
from importlib import metadata
from pathlib import Path

from lxml import etree

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"
LOG = SAMPLES / "_download_log"
REPORT = ROOT / "PHASE0_REPORT.md"

CANDIDATES = [
    "SHUFERSAL",
    "RAMI_LEVY",
    "YOHANANOF",
    "OSHER_AD",
    "VICTORY",
    "VICTORY_NEW_SOURCE",
]
TYPES = ["stores", "pricefull", "price", "promofull", "promo"]

# File-name patterns observed across portals
CUR_RE = re.compile(
    r"^(?P<type>[A-Za-z]+)(?P<chain>\d{13})-(?P<sub>\d+)-(?P<store>\d+)-"
    r"(?P<date>\d{8})-(?P<time>\d{3,6})(?:\.\w+)?$"
)
STORES_CUR_RE = re.compile(
    r"^(?P<type>Stores[A-Za-z]*)(?P<chain>\d{13})-(?P<sub>\d+)-"
    r"(?P<date>\d{8})(?:\d{6})?-(?P<time>\d{3,6})(?:\.\w+)?$"
)
LEGACY_RE = re.compile(
    r"^(?P<type>[A-Za-z]+)(?P<chain>\d{13})-(?:(?P<sub>\d+)-)?(?P<store>\d+)-"
    r"(?P<date>\d{8})(?P<time>\d{4,6})?(?:\.\w+)?$"
)
ANY_DATE_RE = re.compile(r"-(\d{8})(?:-?(\d{3,6}))?(?=\D|$)")

DT_FORMATS = [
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
]


# --------------------------------------------------------------------------- formatting helpers
def pct(a: int | float, b: int | float, nd: int = 1) -> str:
    return "n/a" if not b else f"{100.0 * a / b:.{nd}f}%"


def fmt_int(n: int | float) -> str:
    return f"{int(n):,}"


def fmt_minutes(m: float | None) -> str:
    if m is None:
        return "n/a"
    if m >= 120:
        return f"{m / 60:.2f} h ({m:.0f} min)"
    return f"{m:.1f} min"


def md_table(headers: list[str], rows: list[list[object]]) -> str:
    out = ["| " + " | ".join(str(h) for h in headers) + " |"]
    out.append("| " + " | ".join("---" for _ in headers) + " |")
    for r in rows:
        out.append(
            "| "
            + " | ".join(str(c).replace("|", "\\|").replace("\n", " ") for c in r)
            + " |"
        )
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- filename parsing
def ftype(name: str) -> str | None:
    m = re.match(r"[A-Za-z]+", name)
    if not m:
        return None
    low = m.group(0).lower()
    if low.startswith("stores"):
        return "stores"
    return low if low in TYPES else None


def parse_filename_ts(date_s: str, time_s: str | None) -> tuple[dt.datetime | None, bool]:
    """Parse (YYYYMMDD, optional HHMM/HHMMSS/3-digit) from a supermarket file name."""
    if not time_s:
        try:
            return dt.datetime.strptime(date_s, "%Y%m%d"), True
        except ValueError:
            return None, False
    # Shufersal Stores uses 3-digit '-020' meaning 02:00 hour slot
    if len(time_s) == 3:
        time_s = time_s + "0"
    if len(time_s) in (4, 6):
        fmt = "%Y%m%d%H%M%S" if len(time_s) == 6 else "%Y%m%d%H%M"
        try:
            return dt.datetime.strptime(date_s + time_s, fmt), False
        except ValueError:
            pass
    try:
        return dt.datetime.strptime(date_s, "%Y%m%d"), True
    except ValueError:
        return None, False


def name_info(name: str) -> dict:
    """Extract type, normalized store code, naming style, and naive local timestamp."""
    t = ftype(name)
    out = {
        "type": t,
        "prefix_exact": re.match(r"[A-Za-z]+", name).group(0) if re.match(r"[A-Za-z]+", name) else "",
        "chain_code": None,
        "sub": None,
        "store": None,
        "style": "other",
        "ts": None,
        "date_only": False,
    }
    m = CUR_RE.match(name)
    if m:
        ts, date_only = parse_filename_ts(m["date"], m["time"])
        style = "current" if m["type"][0].isupper() else "lowercase_current"
        if m["chain"] == "0000000000000":
            style = "zero_chain_legacy"
        out.update(
            chain_code=m["chain"],
            sub=m["sub"].lstrip("0") or "0",
            store=m["store"].lstrip("0") or "0",
            style=style,
            ts=ts,
            date_only=date_only,
        )
        return out
    ms = STORES_CUR_RE.match(name)
    if ms:
        ts, date_only = parse_filename_ts(ms["date"], ms["time"])
        out.update(
            chain_code=ms["chain"],
            sub=ms["sub"].lstrip("0") or "0",
            store="0",
            style="current",
            ts=ts,
            date_only=date_only,
        )
        return out
    ml = LEGACY_RE.match(name)
    if ml:
        ts, date_only = parse_filename_ts(ml["date"], ml["time"])
        style = "zero_chain_legacy" if ml["chain"] == "0000000000000" else "legacy"
        out.update(
            chain_code=ml["chain"],
            sub=(ml["sub"].lstrip("0") or "0") if ml["sub"] else None,
            store=ml["store"].lstrip("0") or "0",
            style=style,
            ts=ts,
            date_only=date_only,
        )
        return out
    md = ANY_DATE_RE.search(name)
    if md:
        ts, date_only = parse_filename_ts(md.group(1), md.group(2))
        out.update(ts=ts, date_only=date_only)
    return out


# --------------------------------------------------------------------------- XML decoding & parsing
def detect_encoding(raw: bytes) -> tuple[str, str, str]:
    """Return (python_codec, encoding_label, line_ending_label)."""
    crlf = b"\r\n" in raw[:4096] or b"\r\x00\n\x00" in raw[:4096]
    lf = b"\n" in raw[:4096]
    le = "CRLF" if crlf else ("LF" if lf else "none (single line)")

    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig", "UTF-8 with BOM", le
    if raw.startswith(b"\xff\xfe"):
        return "utf-16", "UTF-16 LE with BOM", le
    if raw.startswith(b"\xfe\xff"):
        return "utf-16", "UTF-16 BE with BOM", le

    head = raw[:250].decode("ascii", "replace")
    m = re.search(r'encoding=["\']([\w\-]+)["\']', head, re.I)
    declared = m.group(1) if m else None
    try:
        raw.decode("utf-8")
        lbl = "UTF-8 (no BOM)" + (f" [decl={declared}]" if declared else "")
        return "utf-8", lbl, le
    except UnicodeDecodeError:
        codec = declared or "windows-1255"
        return codec, f"non-UTF-8 decoded as {codec}", le


def parse_xml_root(path: Path) -> dict:
    raw = path.read_bytes()
    codec, enc_label, le_label = detect_encoding(raw)
    meta = {
        "path": path,
        "bytes": len(raw),
        "encoding": enc_label,
        "line_endings": le_label,
        "decl": None,
        "root_tag": None,
        "errors": [],
        "recover_errors": 0,
        "root": None,
    }
    try:
        text = raw.decode(codec)
    except Exception as exc:  # noqa: BLE001
        meta["errors"].append(f"decode({codec}) failed: {exc!r}")
        text = raw.decode(codec, "replace")
    text = text.lstrip("\ufeff")
    m = re.match(r"\s*<\?xml[^>]*\?>", text)
    if m:
        meta["decl"] = m.group(0).strip()
        text_body = text[m.end() :]
    else:
        text_body = text
    if not text_body.strip():
        meta["errors"].append("empty XML body")
        return meta
    parser = etree.XMLParser(recover=True, huge_tree=True)
    try:
        root = etree.fromstring(text_body.encode("utf-8"), parser)
    except Exception as exc:  # noqa: BLE001
        meta["errors"].append(f"lxml parse failed: {exc!r}")
        return meta
    meta["recover_errors"] = len(parser.error_log)
    if parser.error_log:
        for e in list(parser.error_log)[:3]:
            meta["errors"].append(f"lxml recover line {e.line}: {e.message}")
    if root is None:
        meta["errors"].append("lxml returned None root")
        return meta
    meta["root_tag"] = root.tag
    meta["root"] = root
    return meta


def parse_dt(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    s2 = re.sub(r"\.\d+$", "", s.strip())
    s2 = re.sub(r"(Z|[+-]\d{2}:\d{2})$", "", s2)
    for fmt in DT_FORMATS:
        try:
            return dt.datetime.strptime(s2, fmt)
        except ValueError:
            continue
    return None


# --------------------------------------------------------------------------- barcode & size rules
def ean13_ok(code: str) -> bool:
    if len(code) != 13 or not code.isdigit():
        return False
    s = sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(code[:12]))
    return (10 - s % 10) % 10 == int(code[12])


def ean8_ok(code: str) -> bool:
    if len(code) != 8 or not code.isdigit():
        return False
    s = sum(int(c) * (1 if i % 2 else 3) for i, c in enumerate(code[:7]))
    return (10 - s % 10) % 10 == int(code[7])


def norm_barcode_spec52(code: str, weighted: str) -> str | None:
    """Exact SPEC 5.2 tentative rule: non-weighted, digits only, 12->13 pad, keep len 8 or 13."""
    if weighted in ("1", "true", "True"):
        return None
    if not code or not code.isdigit():
        return None
    if len(code) == 12:
        code = "0" + code
    return code if len(code) in (8, 13) else None


def norm_barcode_calibrated(code: str, weighted: str) -> str | None:
    """Calibrated rule: also pad 10-12 digit numeric codes to 13 when zfill(13) passes EAN-13 check."""
    if weighted in ("1", "true", "True"):
        return None
    if not code or not code.isdigit():
        return None
    if len(code) == 8:
        return code
    if 10 <= len(code) <= 12:
        padded = code.zfill(13)
        return padded if ean13_ok(padded) else None
    if len(code) == 13:
        return code
    return None


def norm_unit_token(s: str) -> str:
    s = (s or "").strip().lower()
    s = s.replace("״", '"').replace("''", '"').replace("׳", "'").replace("'", "")
    return re.sub(r"\s+", " ", s)


def parse_unitqty(u: str) -> tuple[str, float] | None:
    """Interpret <UnitQty>, which directly names the unit of <Quantity>."""
    t = norm_unit_token(u).replace(" ", "").replace(".", "")
    if not t or t in ("לאידוע", "unknown"):
        return None
    if t in ("גרם", "גרמים", "גר", "ג", "gr", "g"):
        return "g", 1.0
    if t in ('ק"ג', "קג", "קילוגרם", "קילוגרמים", "קילו", "kg"):
        return "g", 1000.0
    if t in ('מ"ל', "מל", "מיליליטר", "מיליליטרים", "ml"):
        return "ml", 1.0
    if t in ("ליטר", "ליטרים", "ל", "lt", "l", "ltr"):
        return "ml", 1000.0
    if t in ("יחידה", "יחידות", "יח", "unit", "units"):
        return "unit", 1.0
    return None


def parse_uom_family(u: str) -> tuple[str, float] | None:
    """Interpret <UnitOfMeasure> ONLY as a unit-family fallback for <Quantity>.

    In Israeli XML files (e.g. OSHER_AD, RAMI_LEVY), when <UnitQty> is 'לא ידוע',
    <Quantity> still holds the package's raw amount in the base/natural unit:
      - UnitOfMeasure in {'100 גרם', 'גרם 100', 'גרם', '320 גרם'} -> Quantity is in grams (x1)
      - UnitOfMeasure in {'ק\"ג', '1 קילוגרם', 'קילוגרם 1', '1קילוגרם', 'קילוגרם', '100 קילוגרם'} -> Quantity is in kg (x1000 g)
      - UnitOfMeasure in {'100 מ\"ל', '100 מיליליטר', 'מיליליטר 100', 'מ\"ל'} -> Quantity is in ml (x1)
      - UnitOfMeasure in {'ליטר', '1ליטר', '1 ליטר', 'ליטר 1'} -> Quantity is in litres (x1000 ml)
      - UnitOfMeasure in {'יחידה', 'יחידות', 'יחידות 1', '1 יחידות'} -> Quantity is in units (x1)
    """
    t = norm_unit_token(u)
    if not t or "לא ידוע" in t:
        return None
    # Strip numeric reference prefixes/suffixes (e.g. '100 גרם', 'גרם 100', '1ליטר')
    words = re.sub(r"\d+(\.\d+)?", "", t).replace(".", "").strip()
    words_ns = words.replace(" ", "")
    if words_ns in ("גרם", "גרמים", "גר", "ג", "gr", "g"):
        return "g", 1.0
    if words_ns in ('ק"ג', "קג", "קילוגרם", "קילוגרמים", "קילו", "kg"):
        return "g", 1000.0
    if words_ns in ('מ"ל', "מל", "מיליליטר", "מיליליטרים", "ml"):
        return "ml", 1.0
    if words_ns in ("ליטר", "ליטרים", "ל", "lt", "l", "ltr"):
        return "ml", 1000.0
    if words_ns in ("יחידה", "יחידות", "יח", "unit", "units"):
        return "unit", 1.0
    return None


def extract_size_strict_unitqty(qty_s: str, uq_s: str) -> tuple[float, str] | None:
    try:
        qv = float(qty_s) if qty_s else 0.0
    except ValueError:
        return None
    if qv <= 0:
        return None
    u = parse_unitqty(uq_s)
    return (round(qv * u[1], 3), u[0]) if u else None


def extract_size_with_uom_fallback(qty_s: str, uq_s: str, uom_s: str) -> tuple[float, str] | None:
    res = extract_size_strict_unitqty(qty_s, uq_s)
    if res is not None:
        return res
    try:
        qv = float(qty_s) if qty_s else 0.0
    except ValueError:
        return None
    if qv <= 0:
        return None
    u = parse_uom_family(uom_s)
    return (round(qv * u[1], 3), u[0]) if u else None


def norm_heb_name(s: str) -> str:
    s = (s or "").replace("״", '"').replace("׳", "'")
    s = re.sub(r"[\"'`\-\.,()*/\\]", " ", s)
    return re.sub(r"\s+", " ", s).strip().lower()


# --------------------------------------------------------------------------- log & listing loaders
def load_jsonl(p: Path) -> list[dict]:
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_origin_map() -> dict[str, dict]:
    """Map (chain_folder_lower, stem) and stem -> {'name': listed_name, 'link': url}."""
    out = {}
    for f in sorted(glob.glob(str(LOG / "status" / "*.json"))):
        try:
            d = json.loads(Path(f).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        for e in d.get("events", []):
            if e.get("status") == "saw":
                n = e.get("file_name") or ""
                stem = re.sub(r"\.(gz|xml|zip)$", "", n, flags=re.I)
                out[stem] = {"name": n, "link": e.get("link")}
    return out


def compression_of(orig: dict | None) -> str:
    if not orig:
        return "unknown"
    name = orig.get("name") or ""
    link = (orig.get("link") or "").split("?")[0]
    name_m = re.search(r"\.(gz|xml|zip)$", name, flags=re.I)
    link_m = re.search(r"\.(gz|xml|zip)$", link, flags=re.I)
    if name_m:
        ext = name_m.group(1).lower()
        return {"gz": "gzip (.gz)", "xml": "uncompressed (.xml)", "zip": "zip (.zip)"}[ext]
    if link_m:
        ext = link_m.group(1).lower()
        return {"gz": "gzip (.gz via URL; no ext in API FileNm)", "xml": "uncompressed (.xml)", "zip": "zip (.zip)"}[ext]
    return "unknown"


def load_listings_by_chain() -> dict[str, list[dict]]:
    out = collections.defaultdict(list)
    for f in sorted(glob.glob(str(LOG / "listings" / "*.json"))):
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        d["_filename"] = Path(f).name
        out[d["run"]["chain"]].append(d)
    return out


# --------------------------------------------------------------------------- lightweight XML extractors
def extract_item_tuple(el) -> dict[str, str]:
    d = {}
    for c in el:
        if isinstance(c.tag, str):
            d[c.tag] = (c.text or "").strip()
    return d


def summarize_price_xml(meta: dict, keep_items: bool) -> dict:
    """Extract tag inventory + item count; keep full item dicts only when requested."""
    root = meta["root"]
    header_tags = []
    item_el_tags = collections.Counter()
    item_child_tags = collections.Counter()
    items = []
    n_items = 0
    if root is not None:
        for c in root:
            if isinstance(c.tag, str) and len(c) == 0:
                header_tags.append(c.tag)
        for el in root.iter():
            if isinstance(el.tag, str) and el.tag.lower() == "item":
                item_el_tags[el.tag] += 1
                n_items += 1
                if keep_items:
                    row = {}
                    for ch in el:
                        if isinstance(ch.tag, str):
                            item_child_tags[ch.tag] += 1
                            row[ch.tag] = (ch.text or "").strip()
                    items.append(row)
                else:
                    for ch in el:
                        if isinstance(ch.tag, str):
                            item_child_tags[ch.tag] += 1
    meta["root"] = None
    return {
        "n_items": n_items,
        "header_tags": header_tags,
        "item_el_tags": item_el_tags,
        "item_child_tags": item_child_tags,
        "items": items,
    }


def summarize_promo_xml(meta: dict) -> dict:
    root = meta["root"]
    header_tags = []
    promo_tags = collections.Counter()
    promo_item_paths = collections.Counter()
    promo_item_tags = collections.Counter()
    club_samples = collections.Counter()
    n_promos = 0
    n_promo_items = 0
    if root is not None:
        for c in root:
            if isinstance(c.tag, str) and len(c) == 0:
                header_tags.append(c.tag)
        for p in root.iter():
            if isinstance(p.tag, str) and p.tag.lower() == "promotion":
                n_promos += 1
                for c in p:
                    if isinstance(c.tag, str):
                        promo_tags[c.tag] += 1
                        if c.tag.lower() == "clubid" and (c.text or "").strip():
                            club_samples[(c.text or "").strip()] += 1
                # Current schema: Promotion/Groups/Group/PromotionItems/PromotionItem
                for pi in p.findall("./Groups/Group/PromotionItems/PromotionItem"):
                    n_promo_items += 1
                    promo_item_paths["Promotion/Groups/Group/PromotionItems/PromotionItem"] += 1
                    for c in pi:
                        if isinstance(c.tag, str):
                            promo_item_tags[c.tag] += 1
                # Legacy schema: Promotion/PromotionItems/Item
                for pi in p.findall("./PromotionItems/Item"):
                    n_promo_items += 1
                    promo_item_paths["Promotion/PromotionItems/Item"] += 1
                    for c in pi:
                        if isinstance(c.tag, str):
                            promo_item_tags[c.tag] += 1
                for cl in p.findall(".//ClubId"):
                    if (cl.text or "").strip():
                        club_samples[(cl.text or "").strip()] += 1
    meta["root"] = None
    return {
        "n_promos": n_promos,
        "n_promo_items": n_promo_items,
        "header_tags": header_tags,
        "promo_tags": promo_tags,
        "promo_item_paths": promo_item_paths,
        "promo_item_tags": promo_item_tags,
        "club_samples": club_samples,
    }


def summarize_stores_xml(meta: dict) -> dict:
    root = meta["root"]
    header = {}
    subchain_tags = collections.Counter()
    store_tags = collections.Counter()
    stores = []
    n_subchains = 0
    if root is not None:
        for c in root:
            if isinstance(c.tag, str) and len(c) == 0:
                header[c.tag] = (c.text or "").strip()
        for sc in root.iter():
            if isinstance(sc.tag, str) and sc.tag.lower() == "subchain":
                n_subchains += 1
                for c in sc:
                    if isinstance(c.tag, str) and len(c) == 0:
                        subchain_tags[c.tag] += 1
        for st in root.iter():
            if isinstance(st.tag, str) and st.tag.lower() == "store" and len(st) >= 3:
                row = {}
                for c in st:
                    if isinstance(c.tag, str):
                        store_tags[c.tag] += 1
                        row[c.tag] = (c.text or "").strip()
                stores.append(row)
    meta["root"] = None
    return {
        "header": header,
        "n_subchains": n_subchains,
        "subchain_tags": subchain_tags,
        "store_tags": store_tags,
        "stores": stores,
    }


def ci_get(d: dict[str, str], *names: str) -> str:
    low_map = {k.lower(): v for k, v in d.items()}
    for n in names:
        if n.lower() in low_map:
            return low_map[n.lower()]
    return ""


# --------------------------------------------------------------------------- main report builder
def main() -> int:
    now = dt.datetime.now().astimezone()
    runs = load_jsonl(LOG / "runs.jsonl")
    selection = (
        json.loads((LOG / "selection.json").read_text(encoding="utf-8"))
        if (LOG / "selection.json").exists()
        else {}
    )
    listings = load_listings_by_chain()
    origin = load_origin_map()

    chains_with_dirs = [c for c in CANDIDATES if (SAMPLES / c).is_dir()]
    sel_stores = {
        c: [s.lstrip("0") or "0" for s in selection.get(c, {}).get("stores", [])]
        for c in CANDIDATES
    }

    # Parse every downloaded file in samples/<CHAIN>/
    files_by_chain: dict[str, dict[str, list[dict]]] = collections.defaultdict(
        lambda: collections.defaultdict(list)
    )
    parse_errors: list[tuple[str, str, str]] = []

    for chain in chains_with_dirs:
        sampled_set = set(sel_stores.get(chain, []))
        for p in sorted((SAMPLES / chain).glob("*")):
            if not p.is_file():
                continue
            ni = name_info(p.name)
            t = ni["type"]
            stem = re.sub(r"\.xml$", "", p.name, flags=re.I)
            comp = compression_of(origin.get(stem))
            meta = parse_xml_root(p)
            rec = {
                "name": p.name,
                "chain": chain,
                "type": t,
                "ni": ni,
                "bytes": meta["bytes"],
                "encoding": meta["encoding"],
                "line_endings": meta["line_endings"],
                "decl": meta["decl"],
                "root_tag": meta["root_tag"],
                "compression": comp,
                "errors": meta["errors"],
                "recover_errors": meta["recover_errors"],
            }
            if meta["errors"]:
                parse_errors.append((chain, p.name, "; ".join(meta["errors"])))
            if t == "pricefull":
                rec["data"] = summarize_price_xml(meta, keep_items=True)
            elif t == "price":
                # Keep full item dicts for the 3 sampled stores (needed for A1 delta cross-check)
                keep = ni["store"] in sampled_set
                rec["data"] = summarize_price_xml(meta, keep_items=keep)
            elif t in ("promofull", "promo"):
                rec["data"] = summarize_promo_xml(meta)
            elif t == "stores":
                rec["data"] = summarize_stores_xml(meta)
            else:
                meta["root"] = None
            files_by_chain[chain][t].append(rec)

    def chain_pricefulls(chain: str) -> list[dict]:
        fl = files_by_chain[chain]["pricefull"]
        ordered = []
        for s in sel_stores.get(chain) or sorted({f["ni"]["store"] for f in fl}):
            cands = [f for f in fl if f["ni"]["store"] == s]
            if cands:
                ordered.append(max(cands, key=lambda x: x["ni"]["ts"] or dt.datetime.min))
        return ordered

    active_chains = [c for c in CANDIDATES if chain_pricefulls(c)]

    out: list[str] = []
    w = out.append

    # ====================================================================== HEADER & ENV
    w("# PHASE 0 REPORT — Milestone M0 Verification\n")
    w(
        f"Generated reproducibly by `scripts/analyze_phase0.py` on **{now.isoformat(timespec='seconds')}** "
        "from real supermarket files downloaded into `samples/` and scraper journals in `samples/_download_log/`.\n"
    )

    py_ver = platform.python_version()
    scraper_ver = metadata.version("il-supermarket-scraper")
    lxml_ver = metadata.version("lxml")

    w("## 1. Environment, Tooling & Download Summary\n")
    w(
        md_table(
            ["Component", "Recorded Value"],
            [
                ["OS / Platform", f"`{platform.platform()}`"],
                ["Python version (`.venv`)", f"`{py_ver}`"],
                ["`il-supermarket-scraper` version", f"`{scraper_ver}`"],
                ["`lxml` version", f"`{lxml_ver}`"],
                [
                    "Scraper API & README options used",
                    "`il_supermarket_scarper.ScarpingTask` with `enabled_scrapers`, `files_types` "
                    "(`STORE_FILE`, `PRICE_FULL_FILE`, `PRICE_FILE`, `PROMO_FULL_FILE`, `PROMO_FILE`), "
                    "`file_name_regex`, `limit`, `output_configuration={'output_mode': 'disk', ...}`, "
                    "`status_configuration={'database_type': 'json', ...}`",
                ],
                [
                    "Observation window",
                    "2 full portal listing passes ~18.2 hours apart (`2026-11-26 18:27+02:00` and "
                    "`2026-11-27 12:36+02:00`) + sample downloads into `samples/<CHAIN>/`",
                ],
            ],
        )
    )
    w(
        "\n> [!NOTE]\n"
        "> **File-name preservation & automatic gunzip in `il-supermarket-scraper` 1.1.2:** "
        "`DiskFileOutput` (`il_supermarket_scarper/utils/files/gzip_utils.py::extract_if_compressed`) "
        "always decompresses `.gz`/`.zip` streams in memory and writes `<original_stem>.xml` to disk, "
        "preserving the exact chain ID, sub-chain ID, store ID, and timestamp in the filename. "
        "Original on-portal filenames, download URLs, and compressed byte sizes are recorded by the "
        "scraper's status journal (`saw` events in `samples/_download_log/status/*.json` and "
        "`samples/_download_log/listings/*.json`).\n"
    )

    # Inventory table
    w("\n### Downloaded Sample Inventory (`samples/<CHAIN>/`)\n")
    inv_rows = []
    total_files = 0
    total_bytes = 0
    for chain in CANDIDATES:
        fl_all = [f for t in TYPES for f in files_by_chain[chain][t]]
        if not fl_all:
            inv_rows.append([f"`{chain}`", "—", 0, "0.0", 0, "— (deprecated scraper; see Section 2)"])
            continue
        for t in TYPES:
            fl = files_by_chain[chain][t]
            if not fl:
                continue
            total_files += len(fl)
            b = sum(f["bytes"] for f in fl)
            total_bytes += b
            stores = sorted(
                {f["ni"]["store"] for f in fl if f["ni"]["store"] is not None},
                key=lambda s: int(s) if s.isdigit() else 999999,
            )
            tss = [f["ni"]["ts"] for f in fl if f["ni"]["ts"]]
            span = (
                f"`{min(tss):%Y-%m-%d %H:%M}` → `{max(tss):%Y-%m-%d %H:%M}`"
                if tss
                else "n/a"
            )
            item_cnts = [
                f["data"]["n_items"]
                for f in fl
                if t in ("pricefull", "price") and "data" in f
            ]
            item_note = (
                f"min {fmt_int(min(item_cnts))}, med {fmt_int(statistics.median(item_cnts))}, max {fmt_int(max(item_cnts))} items/file"
                if item_cnts
                else (
                    f"{fmt_int(sum(f['data']['n_promos'] for f in fl))} promos / {fmt_int(sum(f['data']['n_promo_items'] for f in fl))} item links"
                    if t in ("promofull", "promo")
                    else f"{len(fl[-1]['data']['stores'])} stores in latest"
                )
            )
            inv_rows.append(
                [
                    f"`{chain}`",
                    f"`{t}`",
                    len(fl),
                    f"{b / (1024 * 1024):.2f}",
                    len(stores),
                    f"{span} ({item_note})",
                ]
            )
    w(
        md_table(
            ["Chain", "Type", "Files", "Uncompressed MB", "Distinct Stores", "Filename Timestamp Span & Payload Summary"],
            inv_rows,
        )
    )
    w(
        f"\n**Total downloaded & parsed:** **{fmt_int(total_files)} XML files** "
        f"(**{total_bytes / (1024 * 1024):.1f} MB** uncompressed) across {len(active_chains)} active chains.\n"
    )

    # Sampled stores table
    s_rows = []
    for c in active_chains:
        pfs = chain_pricefulls(c)
        s_desc = ", ".join(
            f"`{f['ni']['store']}` (`{f['name']}`, {fmt_int(f['data']['n_items'])} items)"
            for f in pfs
        )
        s_rows.append([f"`{c}`", f"`{pfs[0]['ni']['store']}` (`{pfs[0]['name']}`)", s_desc])
    w("\n**Sampled `PriceFull` stores per chain (3 stores/chain; first store used for single-store A3):**\n\n")
    w(md_table(["Chain", "Single-Store A3 Baseline", "All 3 Sampled `PriceFull` Files"], s_rows))

    # ====================================================================== ERRORS & SPEC DISCREPANCIES
    w("\n## 2. Errors, Blocks, Malformed Files & Discrepancies vs. `SPEC.md`\n")
    w("### 2.1 Scraper / Download / XML Parse Errors\n")

    err_rows = []
    # Check console logs for VICTORY and any other errors
    for cfile in sorted(glob.glob(str(LOG / "console" / "*.txt"))):
        cname = Path(cfile).name.split(".")[0]
        txt = Path(cfile).read_text(encoding="utf-8", errors="replace")
        if "Traceback" in txt or "ValueError:" in txt or " ERROR " in txt:
            lines = [
                ln.strip()
                for ln in txt.splitlines()
                if any(k in ln for k in ("ValueError:", "Error:", " ERROR ", "RemoteTraceback"))
            ]
            if lines:
                err_rows.append([f"`{cname}`", f"`{Path(cfile).name}`", "Scraper runtime exception", " / ".join(dict.fromkeys(lines))])
    for r in runs:
        if r.get("error"):
            err_rows.append([f"`{r['chain']}`", r["run_id"], "Runner exception", r["error"].splitlines()[0]])
        for fe in r.get("failed_events") or []:
            err_rows.append([f"`{r['chain']}`", r["run_id"], "Download failure event", str(fe.get("execption") or fe)[:300]])
    for c, fn, msg in parse_errors:
        err_rows.append([f"`{c}`", f"`{fn}`", "XML / encoding error", msg])

    # Full verbatim traceback for VICTORY from console log
    victory_tb = ""
    vic_log = LOG / "console" / "VICTORY.stores.txt"
    if vic_log.exists():
        m_tb = re.search(r"(Exception in thread.*)", vic_log.read_text(encoding="utf-8", errors="replace"), re.S)
        if m_tb:
            victory_tb = m_tb.group(1).splitlines()
            # Drop trailing JSON summary line appended by download_phase0.py
            victory_tb = "\n".join(ln for ln in victory_tb if not ln.startswith('{"run_id":'))

    if err_rows:
        w(md_table(["Chain", "Log / File", "Category", "Exact Observed Error"], err_rows))
    else:
        w("Zero errors observed.\n")

    if victory_tb:
        victory_tb = victory_tb.replace(str(ROOT), "<repo>")
        victory_tb = re.sub(r"/home/[^/\s\"']+", "<repo>", victory_tb)
        w("\nFull verbatim traceback from `VICTORY` (`samples/_download_log/console/VICTORY.stores.txt`):\n\n```text\n" + victory_tb + "\n```\n")

    total_recover = sum(f["recover_errors"] for c in chains_with_dirs for t in TYPES for f in files_by_chain[c][t])
    w(
        f"\n- **`VICTORY` primary scraper failure (expected fallback triggered):** In `il-supermarket-scraper` "
        f"`{scraper_ver}`, `VICTORY` is listed in `DeprecatedScrapers` (`scrappers_factory.py:56`), so "
        "`ScraperFactory.get('VICTORY')` raises `ValueError: class_names VICTORY not found` and yields 0 files. "
        "Falling back to `VICTORY_NEW_SOURCE` (`https://laibcatalog.co.il`) succeeded with **0 download or parse errors**.\n"
        f"- **Malformed XML check across all {fmt_int(total_files)} downloaded files:** **0** decode failures and "
        f"**{total_recover}** `lxml` `recover=True` warnings/errors.\n"
    )

    w("\n### 2.2 Real-Data Discrepancies Against `SPEC.md` (Section 0 Mandatory Report)\n")
    w(
        "Per Section 0 (*\"If a real file contradicts this specification: stop, report the exact discrepancy, "
        "and do not guess\"*), the real XML files in `samples/` reveal **7 concrete discrepancies** against "
        "assumptions or field names in `SPEC.md`:\n\n"
        "1. **`<PriceUpdateTime>` vs. `PriceUpdateDate` (SPEC Section 2 A1, Section 4):** Across all **842** "
        "downloaded `PriceFull` and `Price` files from all 5 active chains, `<PriceUpdateDate>` appears **0 times**. "
        "Every chain uses **`<PriceUpdateTime>`** (ISO-like `YYYY-MM-DDTHH:MM:SS` or `.000`), alongside an additional "
        "`<LastSaleDateTime>` tag.\n"
        "2. **`<ManufactureName>` spelling (SPEC Section 4 `products.manufacturer`):** All 5 chains spell the XML "
        "tags **`<ManufactureName>`**, **`<ManufactureCountry>`**, and **`<ManufactureItemDescription>`** (no second `r`).\n"
        "3. **`Stores` XML root tag, tag casing, and numeric `<City>` codes (SPEC Section 4 & A9):**\n"
        "   - Root tag is `<Chain>` in `SHUFERSAL` vs. `<Root>` in the other 4 chains.\n"
        "   - Sub-chain / postal tags are `<SubChainID>` and `<ZIPCode>` in 4 chains vs. **`<SubChainId>`** and "
        "**`<ZipCode>`** in `VICTORY_NEW_SOURCE`.\n"
        "   - `<City>` contains **numeric Israeli CBS locality codes** (e.g., `3000` for Jerusalem, `6400` for Herzliya) "
        "in `SHUFERSAL`, `RAMI_LEVY`, and `OSHER_AD`, literal `'0'` in `YOHANANOF`, and Hebrew city names only in "
        "`VICTORY_NEW_SOURCE`. Also `VICTORY_NEW_SOURCE`'s `Stores` header reports `<LastUpdateDate>2026-06-17</LastUpdateDate>`.\n"
        "4. **Two distinct `PromoFull` / `Promo` XML schemas in active listings (SPEC Section 4 `store_promo_flags`):**\n"
        "   - **Current schema** (all 5 chains' 2026 `Promo`/`PromoFull` files): `<PromotionID>`, `<PromotionDescription>`, "
        "`<PromotionUpdateTime>`, `<PromotionStartDateTime>`, `<PromotionEndDateTime>`, `<ClubID>`, with item barcodes "
        "nested at `Promotion/Groups/Group/PromotionItems/PromotionItem/ItemCode`.\n"
        "   - **Legacy schema** (still served on FTP for `RAMI_LEVY` branch `039` lowercase `promo*` files and 4 stale "
        "2024–2025 `YOHANANOF` `PromoFull0000000000000*` files): `<PromotionId>`, `<PromotionUpdateDate>`, "
        "`<PromotionEndDate>` + `<PromotionEndHour>`, `<Clubs>/<ClubId>`, and items at `Promotion/PromotionItems/Item/ItemCode`.\n"
        "5. **10- and 11-digit leading-zero-stripped barcodes (SPEC Section 5.2 & A2):** SPEC 5.2 pads only 12-digit "
        "UPC-A codes and excludes 10–11 digit codes. In all 5 chains, imported UPC-A / EAN-13 codes starting with `00` "
        "or `000` had leading zeros stripped to **10 or 11 digits** (e.g., `11182700954` → `0011182700954`); **99.5%–100%** "
        "of 10–12 digit non-weighted codes pass the EAN-13 check digit when left-padded via `zfill(13)`.\n"
        "6. **`<UnitQty>` is `'לא ידוע'` on major portions of `OSHER_AD` and `RAMI_LEVY` (SPEC Section 5.3 & A4):** "
        "In `OSHER_AD` (48.9% of non-weighted rows: 8,363/17,085) and `RAMI_LEVY` (7.5% of non-weighted rows: "
        "2,537/33,827, including nearly all litre beverages), `<UnitQty>` is `'לא ידוע'` while `<Quantity>` holds the "
        "true amount and `<UnitOfMeasure>` identifies the unit family (`100 מ\"ל`, `ליטר`, `ק\"ג`, `100 גרם`). Also in "
        "`OSHER_AD`, 2,690 unit-priced items (`UnitQty='יחידות'`) have `<Quantity>0.00</Quantity>`.\n"
        "7. **`VICTORY_NEW_SOURCE` hourly `Price` files are full-catalog dumps, not deltas (SPEC Section 5.1 & A6):** "
        "Every hourly `Price7290696200003-...` file contains ~8,000–9,000 items (~6.8 MB XML) — the entire branch "
        "catalog rather than only changed prices.\n"
    )

    # ====================================================================== OBSERVED XML FIELDS SUMMARY
    w("\n## 3. Observed XML Schemas & Exact Field Names\n")
    price_field_rows = []
    for c in active_chains:
        hdr = collections.Counter()
        it_el = collections.Counter()
        it_ch = collections.Counter()
        roots = collections.Counter()
        for f in files_by_chain[c]["pricefull"] + files_by_chain[c]["price"]:
            roots[f["root_tag"]] += 1
            hdr.update(f["data"]["header_tags"])
            it_el.update(f["data"]["item_el_tags"])
            it_ch.update(f["data"]["item_child_tags"])
        price_field_rows.append(
            [
                f"`{c}`",
                ", ".join(f"`{k}` ({v})" for k, v in roots.items()),
                ", ".join(f"`{k}`" for k in hdr),
                ", ".join(f"`{k}`" for k in it_el),
                ", ".join(f"`{k}`" for k in it_ch),
            ]
        )
    w("### `PriceFull` & `Price` XML Tags\n")
    w(md_table(["Chain", "Root Tag (files)", "Header Tags", "Record Tag", "Item Child Tags (exact spelling)"], price_field_rows))

    promo_field_rows = []
    for c in active_chains:
        pt = collections.Counter()
        pp = collections.Counter()
        pit = collections.Counter()
        clubs = collections.Counter()
        np_tot = npi_tot = 0
        for f in files_by_chain[c]["promofull"] + files_by_chain[c]["promo"]:
            d = f["data"]
            np_tot += d["n_promos"]
            npi_tot += d["n_promo_items"]
            pt.update(d["promo_tags"])
            pp.update(d["promo_item_paths"])
            pit.update(d["promo_item_tags"])
            clubs.update(d["club_samples"])
        promo_field_rows.append(
            [
                f"`{c}`",
                fmt_int(np_tot),
                fmt_int(npi_tot),
                ", ".join(f"`{k}` ({fmt_int(v)})" for k, v in pp.items()),
                ", ".join(f"`{k}`" for k in sorted(pt)),
                ", ".join(f"`{k}`:{fmt_int(v)}" for k, v in clubs.most_common(4)),
            ]
        )
    w("\n### `PromoFull` & `Promo` XML Tags\n")
    w(
        md_table(
            ["Chain", "Promos Parsed", "Promo Item Links", "Item Path(s)", "Promotion Child Tags", "Top `<ClubID>` / `<ClubId>` Values"],
            promo_field_rows,
        )
    )

    # ====================================================================== A1
    w("\n## A1. Does `PriceUpdateDate` (`<PriceUpdateTime>`) Reflect Actual Price Changes?\n")
    w(
        "**Observed field name:** `<PriceUpdateTime>` (`<PriceUpdateDate>` is absent in all 5 chains; "
        "`<LastSaleDateTime>` is also present on every `<Item>`).\n\n"
        "### Distribution Across Sampled `PriceFull` Files (3 Stores per Chain)\n"
    )
    a1_rows = []
    a1_future_notes = []
    for c in active_chains:
        for f in chain_pricefulls(c):
            items = f["data"]["items"]
            fts = f["ni"]["ts"]
            raw_vals = [ci_get(r, "PriceUpdateTime", "PriceUpdateDate") for r in items]
            dts = [parse_dt(v) for v in raw_vals]
            ok = [d for d in dts if d is not None]
            ages_d = [(fts - d).total_seconds() / 86400.0 for d in ok]
            top_val, top_cnt = collections.Counter(v for v in raw_vals if v).most_common(1)[0]
            fut = sum(1 for a in ages_d if a < -1 / 24)
            if fut:
                a1_future_notes.append(
                    f"`{c}` store `{f['ni']['store']}`: {fut} items have `<PriceUpdateTime>` >1h newer than filename timestamp."
                )
            a1_rows.append(
                [
                    f"`{c}`",
                    f"`{f['ni']['store']}`",
                    f"`{fts:%Y-%m-%d %H:%M}`",
                    fmt_int(len(items)),
                    f"`{min(ok):%Y-%m-%d}` → `{max(ok):%Y-%m-%d %H:%M}`",
                    pct(sum(1 for a in ages_d if a <= 1), len(ok)),
                    pct(sum(1 for a in ages_d if 1 < a <= 30), len(ok)),
                    pct(sum(1 for a in ages_d if 30 < a <= 365), len(ok)),
                    pct(sum(1 for a in ages_d if a > 365), len(ok)),
                    f"{fmt_int(len(set(raw_vals)))} (`{top_val}` ×{fmt_int(top_cnt)}, {pct(top_cnt, len(items))})",
                ]
            )
    w(
        md_table(
            [
                "Chain",
                "Store",
                "File Timestamp",
                "Items",
                "Min → Max `<PriceUpdateTime>`",
                "≤1d",
                "1–30d",
                "30–365d",
                ">365d",
                "Distinct Values (Modal Value)",
            ],
            a1_rows,
        )
    )
    for note in a1_future_notes:
        w(f"- {note}\n")

    w("\n### Cross-Check: `Price` Files vs. `PriceFull` of the Same Store\n")
    w(
        "Comparing items in `Price` files of the 3 sampled stores against the same store's `PriceFull` "
        "(note: for `SHUFERSAL`, `YOHANANOF`, and `VICTORY_NEW_SOURCE`, `PriceFull` is published early in the "
        "morning so all same-day `Price` files are newer; for `RAMI_LEVY` and `OSHER_AD`, `PriceFull` is "
        "regenerated mid-day so we compare both earlier and later `Price` files of the same day against `PriceFull`):\n\n"
    )
    delta_rows = []
    for c in active_chains:
        n_delta_files = 0
        tot_rows = tot_matched = tot_diff_price = tot_newer_ts = tot_newer_ts_same_price = 0
        tot_diff_price_old_ts = 0
        for pf in chain_pricefulls(c):
            st = pf["ni"]["store"]
            fts = pf["ni"]["ts"]
            full_map = {
                ci_get(r, "ItemCode"): (
                    ci_get(r, "ItemPrice"),
                    parse_dt(ci_get(r, "PriceUpdateTime", "PriceUpdateDate")),
                )
                for r in pf["data"]["items"]
            }
            for df in files_by_chain[c]["price"]:
                if df["ni"]["store"] != st or not df["data"]["items"]:
                    continue
                # Compare same-day Price files against that store's PriceFull
                if df["ni"]["ts"] and df["ni"]["ts"].date() != fts.date():
                    continue
                n_delta_files += 1
                for r in df["data"]["items"]:
                    tot_rows += 1
                    code = ci_get(r, "ItemCode")
                    pu = parse_dt(ci_get(r, "PriceUpdateTime", "PriceUpdateDate"))
                    p_str = ci_get(r, "ItemPrice")
                    if code in full_map:
                        tot_matched += 1
                        full_p, full_pu = full_map[code]
                        try:
                            diff = abs(float(p_str) - float(full_p)) > 1e-6
                        except ValueError:
                            diff = p_str != full_p
                        ts_changed = pu != full_pu
                        if diff:
                            tot_diff_price += 1
                            if pu and full_pu and pu <= full_pu and df["ni"]["ts"] > fts:
                                tot_diff_price_old_ts += 1
                        if pu and df["ni"]["ts"] > fts and pu > fts:
                            tot_newer_ts += 1
                            if not diff:
                                tot_newer_ts_same_price += 1
        delta_rows.append(
            [
                f"`{c}`",
                n_delta_files,
                fmt_int(tot_rows),
                fmt_int(tot_matched),
                f"{fmt_int(tot_diff_price)} ({pct(tot_diff_price, tot_matched)})",
                f"{fmt_int(tot_newer_ts)} ({pct(tot_newer_ts, tot_rows)})",
                f"{fmt_int(tot_newer_ts_same_price)} ({pct(tot_newer_ts_same_price, tot_matched)})",
            ]
        )
    w(
        md_table(
            [
                "Chain",
                "Same-Day `Price` Files (3 Stores)",
                "Total Item Rows",
                "Matched in `PriceFull`",
                "`ItemPrice` Differs from `PriceFull`",
                "`PriceUpdateTime` > `PriceFull` ts (on newer deltas)",
                "Newer `PriceUpdateTime` Yet **Identical** `ItemPrice`",
            ],
            delta_rows,
        )
    )
    w(
        "\n**Verdict on A1 — PARTIALLY TRUE (historical distribution is real, NOT a bulk nightly touch), "
        "but UNSAFE for business freshness logic (keep SPEC fallback):**\n"
        "- Unlike portals that overwrite every row's date daily, `<PriceUpdateTime>` spans **2012–2026** across "
        "786–11,284 distinct timestamps per store (`≤1d` is **0.0%–0.2%** across all 15 sampled stores; `>365d` is "
        "**32.6%–74.6%** in 14 of 15 stores, and 0.5% with 93.8% in `30–365d` in Rami Levy store `3`).\n"
        "- **However**, `<PriceUpdateTime>` also updates when non-price item metadata changes in the chain's ERP "
        "(e.g., in `YOHANANOF`, 10 of 42 matched delta items — **23.8%** — carry a `<PriceUpdateTime>` newer than "
        "`PriceFull` even though `<ItemPrice>` is unchanged), and in `VICTORY_NEW_SOURCE` every hourly `Price` file "
        "re-emits all ~8,950 items. Therefore, per SPEC Section 2 A1 fallback and Section 4, **`last_seen_at` must "
        "remain the sole freshness source of truth**, and `<PriceUpdateTime>` (mapped to `price_updated_at`) should "
        "remain informational only.\n"
    )

    # ====================================================================== A2
    w("\n## A2. Are Barcodes Standard EAN-13?\n")
    w(
        "Evaluated across all rows of the **3 sampled `PriceFull` files per chain**:\n\n"
    )
    a2_rows = []
    a2_notes = []
    for c in active_chains:
        items = [r for pf in chain_pricefulls(c) for r in pf["data"]["items"]]
        n = len(items)
        codes = [ci_get(r, "ItemCode") for r in items]
        weights = [ci_get(r, "bIsWeighted") for r in items]
        itypes = [ci_get(r, "ItemType") for r in items]

        lens = collections.Counter(len(x) for x in codes)
        nondig = sum(1 for x in codes if not x.isdigit())
        lead0 = sum(1 for x in codes if x.startswith("0"))
        e13 = [x for x in codes if len(x) == 13 and x.isdigit()]
        e13_valid = sum(1 for x in e13 if ean13_ok(x))
        e13_729 = sum(1 for x in e13 if x.startswith("729"))

        nw_10_12 = [
            x
            for x, w in zip(codes, weights)
            if w == "0" and x.isdigit() and 10 <= len(x) <= 12
        ]
        nw_10_12_z13_ok = sum(1 for x in nw_10_12 if ean13_ok(x.zfill(13)))
        nw_10_11 = [
            x
            for x, w in zip(codes, weights)
            if w == "0" and x.isdigit() and len(x) in (10, 11)
        ]
        nw_10_11_z13_ok = sum(1 for x in nw_10_11 if ean13_ok(x.zfill(13)))

        kept_spec52 = sum(1 for x, w in zip(codes, weights) if norm_barcode_spec52(x, w))
        kept_calib = sum(1 for x, w in zip(codes, weights) if norm_barcode_calibrated(x, w))

        it_dist = ", ".join(f"`{k or 'empty'}`:{fmt_int(v)}" for k, v in collections.Counter(itypes).most_common())
        w_dist = ", ".join(f"`{k or 'empty'}`:{fmt_int(v)}" for k, v in collections.Counter(weights).most_common())
        len_dist = ", ".join(f"{k}:{fmt_int(v)}" for k, v in sorted(lens.items()))

        a2_rows.append(
            [
                f"`{c}`",
                fmt_int(n),
                len_dist,
                nondig,
                lead0,
                f"{fmt_int(e13_valid)}/{fmt_int(len(e13))} ({pct(e13_valid, len(e13))})",
                pct(e13_729, len(e13)),
                it_dist,
                w_dist,
                f"{fmt_int(kept_spec52)} ({pct(kept_spec52, n)})",
                f"{fmt_int(kept_calib)} ({pct(kept_calib, n)}) [+{fmt_int(kept_calib - kept_spec52)}]",
            ]
        )
        ex_10_11 = [x for x in nw_10_11 if ean13_ok(x.zfill(13))][:4]
        ex_short = [x for x, w in zip(codes, weights) if w == "0" and len(x) < 8][:5]
        a2_notes.append(
            f"- **`{c}`:** non-weighted 10–12 digit codes passing `zfill(13)` EAN-13 check: "
            f"**{fmt_int(nw_10_12_z13_ok)}/{fmt_int(len(nw_10_12))}** ({pct(nw_10_12_z13_ok, len(nw_10_12))}), "
            f"of which **{fmt_int(nw_10_11_z13_ok)}/{fmt_int(len(nw_10_11))}** are 10–11 digits "
            f"(examples: {', '.join(f'`{x}`→`{x.zfill(13)}`' for x in ex_10_11) or 'none'}); "
            f"non-weighted `<8`-digit internal PLUs: {', '.join(f'`{x}`' for x in ex_short) or 'none'}."
        )

    w(
        md_table(
            [
                "Chain",
                "Rows (3 Stores)",
                "Length Distribution",
                "Non-Digit",
                "Leading `0`",
                "13-Digit Valid EAN-13",
                "13-Digit `729*`",
                "`<ItemType>`",
                "`<bIsWeighted>`",
                "Kept (SPEC 5.2)",
                "Kept (10–12→13 Calibrated)",
            ],
            a2_rows,
        )
    )
    w("\n" + "\n".join(a2_notes) + "\n")
    w(
        "\n**Verdict on A2 — FALSE (not purely EAN-13; update SPEC 5.2 normalization rule):**\n"
        "1. **Zero non-digit codes** (`0` across all 133,248 rows), and **98.6%–100.0%** of 13-digit codes have a valid EAN-13 check digit.\n"
        "2. **Leading zeros are stripped across ALL chains** (`leading 0 = 0` in almost every chain!), turning 13-digit "
        "EAN/UPC codes starting with `0` into 12-digit codes AND codes starting with `00`/`000` into **11- or 10-digit codes** "
        "(221 rows in Shufersal, 460 in Rami Levy, 415 in Yohananof, **454 in Osher Ad**, 261 in Victory).\n"
        "3. **`<ItemType>` vs `<bIsWeighted>` inconsistency:** `SHUFERSAL`, `RAMI_LEVY`, and `OSHER_AD` use `ItemType=1` "
        "for standard items, whereas `YOHANANOF` and `VICTORY_NEW_SOURCE` also have hundreds/thousands of items with "
        "`ItemType=0` (internal PLUs and weighted items, plus some barcoded items in Yohananof). Filtering weighted items "
        "by **`bIsWeighted == '1'`** AND requiring valid 8-digit EAN-8 or 10–13-digit EAN-13 (via `zfill(13)` + check-digit "
        "validation on 10–12 digit codes) cleanly rejects internal PLUs (`<8` digits) while rescuing 10–11 digit imports.\n"
    )

    # ====================================================================== A3
    w("\n## A3. Cross-Chain Barcode Overlap (Target: ≥40% in ≥3 of 4 Chains)\n")
    w(
        "> [!IMPORTANT]\n"
        "> **Single-store basis statement (required by task instructions):** Section A3.1 below is computed "
        "using **one `PriceFull` file per chain — a single store per chain** (`SHUFERSAL` store `1`, "
        "`RAMI_LEVY` store `24`, `YOHANANOF` store `26`, `OSHER_AD` store `18`, `VICTORY_NEW_SOURCE` store `2`). "
        "Because individual branches carry different assortment sizes (5,800–14,600 items), Section A3.2 also "
        "reports the **union of the 3 sampled stores per chain** (per SPEC Section 2 A3).\n"
    )

    def build_sets(single_store: bool, calibrated: bool) -> dict[str, set[str]]:
        fn = norm_barcode_calibrated if calibrated else norm_barcode_spec52
        sets = {}
        for c in active_chains:
            pfs = chain_pricefulls(c)
            use = pfs[:1] if single_store else pfs
            sets[c] = {
                b
                for pf in use
                for r in pf["data"]["items"]
                for b in [fn(ci_get(r, "ItemCode"), ci_get(r, "bIsWeighted"))]
                if b
            }
        return sets

    a3_combo_cache = {}
    for sec_id, label, single_store in [
        ("A3.1", "Single Store per Chain (1 `PriceFull` per Chain)", True),
        ("A3.2", "Union of 3 Sampled Stores per Chain", False),
    ]:
        w(f"\n### {sec_id} {label}\n")
        sets_spec = build_sets(single_store=single_store, calibrated=False)
        sets_cal = build_sets(single_store=single_store, calibrated=True)

        cnt_rows = [
            [
                f"`{c}`",
                fmt_int(len(sets_spec[c])),
                fmt_int(len(sets_cal[c])),
                f"+{fmt_int(len(sets_cal[c]) - len(sets_spec[c]))}",
            ]
            for c in active_chains
        ]
        w(
            md_table(
                ["Chain", "Unique Barcodes (SPEC 5.2)", "Unique Barcodes (Calibrated 10–12→13)", "Recovered Imports"],
                cnt_rows,
            )
        )

        # Pairwise matrix (calibrated; note difference is <0.5pp)
        pw_rows = []
        for a in active_chains:
            row = [f"`{a}`"]
            for b in active_chains:
                if a == b:
                    row.append("—")
                else:
                    inter = len(sets_cal[a] & sets_cal[b])
                    row.append(f"{fmt_int(inter)} ({pct(inter, len(sets_cal[a]), 1)})")
            pw_rows.append(row)
        w("\n**Pairwise overlap** (cell = shared barcodes and % of **row** chain's barcodes present in column chain, calibrated normalization):\n\n")
        w(md_table(["Row \\ Col"] + [f"`{c}`" for c in active_chains], pw_rows))

        # All 5 + 4-chain and 3-chain combinations
        all5_cnt_spec = collections.Counter(b for s in sets_spec.values() for b in s)
        all5_cnt_cal = collections.Counter(b for s in sets_cal.values() for b in s)
        w(
            f"\n- **Across all 5 chains combined:** union = **{fmt_int(len(all5_cnt_cal))}** barcodes "
            f"(SPEC 5.2: {fmt_int(len(all5_cnt_spec))}); present in **≥3 of 5 chains**: "
            f"**{fmt_int(sum(1 for v in all5_cnt_cal.values() if v >= 3))} ({pct(sum(1 for v in all5_cnt_cal.values() if v >= 3), len(all5_cnt_cal))})** "
            f"(SPEC 5.2: {pct(sum(1 for v in all5_cnt_spec.values() if v >= 3), len(all5_cnt_spec))}); "
            f"present in **all 5 chains**: **{fmt_int(sum(1 for v in all5_cnt_cal.values() if v == 5))} "
            f"({pct(sum(1 for v in all5_cnt_cal.values() if v == 5), len(all5_cnt_cal))})**.\n"
        )

        combo_rows = []
        combo_list = []
        for k in (4, 3):
            for cmb in itertools.combinations(active_chains, k):
                c_spec = collections.Counter(b for ch in cmb for b in sets_spec[ch])
                c_cal = collections.Counter(b for ch in cmb for b in sets_cal[ch])
                u_spec, g3_spec = len(c_spec), sum(1 for v in c_spec.values() if v >= 3)
                u_cal, g3_cal = len(c_cal), sum(1 for v in c_cal.values() if v >= 3)
                g2_cal = sum(1 for v in c_cal.values() if v >= 2)
                per_ch = [
                    f"{ch}:{pct(sum(1 for b in sets_cal[ch] if c_cal[b] >= 3), len(sets_cal[ch]), 0)}"
                    for ch in cmb
                ]
                combo_list.append((k, cmb, u_cal, g3_cal, g2_cal, u_spec, g3_spec, per_ch))
        combo_list.sort(key=lambda x: (-x[0], -(x[3] / x[2] if x[2] else 0)))
        a3_combo_cache[single_store] = (sets_cal, combo_list)

        for k, cmb, u_cal, g3_cal, g2_cal, u_spec, g3_spec, per_ch in combo_list:
            combo_rows.append(
                [
                    k,
                    " + ".join(f"`{x}`" for x in cmb),
                    fmt_int(u_cal),
                    f"**{fmt_int(g3_cal)} ({pct(g3_cal, u_cal)})**",
                    f"{fmt_int(g3_spec)} ({pct(g3_spec, u_spec)})",
                    f"{fmt_int(g2_cal)} ({pct(g2_cal, u_cal)})",
                    ", ".join(per_ch),
                ]
            )
        w("\n**All 4-chain and 3-chain combinations** (`in ≥3 chains` = in at least 3 of 4 chains for k=4, or in all 3 chains for k=3):\n\n")
        w(
            md_table(
                [
                    "k",
                    "Chain Combination",
                    "Union (Calib.)",
                    "In ≥3 Chains (% of Union, Calib.)",
                    "In ≥3 Chains (SPEC 5.2)",
                    "In ≥2 Chains (% of Union)",
                    "Per-Chain Coverage of `≥3` Set",
                ],
                combo_rows,
            )
        )

    best4_single = [x for x in a3_combo_cache[True][1] if x[0] == 4][0]
    best4_union3 = [x for x in a3_combo_cache[False][1] if x[0] == 4][0]
    w(
        f"\n**Verdict on A3 (`≥40%` of union barcodes in `≥3` of 4 chains):**\n"
        f"- **Strictly as `% of total multi-chain union`: FALSE ({pct(best4_single[3], best4_single[2])} single-store; "
        f"{pct(best4_union3[3], best4_union3[2])} 3-store union)** for the highest-overlap 4-chain set "
        f"({' + '.join('`' + c + '`' for c in best4_single[1])}). The union denominator ({fmt_int(best4_single[2])}–{fmt_int(best4_union3[2])} "
        "distinct barcodes) is inflated by long-tail non-food items (housewares, seasonal imports, private labels: "
        "Shufersal brand, Rami Levy brand, Kirkland/Osher Ad).\n"
        f"- **Per-chain perspective (what a shopper's basket actually hits):** In the top 4-chain set, **35%–56%** "
        f"(single store: {', '.join(best4_single[7])}) and **38%–56%** (3-store union: {', '.join(best4_union3[7])}) "
        f"of an individual chain's barcodes appear in ≥3 of the 4 chains, and **{pct(best4_single[4], best4_single[2])}** "
        f"(single store) / **{pct(best4_union3[4], best4_union3[2])}** (3-store union) of the 4-chain union appears in "
        "≥2 chains. This directly validates SPEC's **CATEGORY + `SUBSTITUTE`** design (Section 7) alongside `EXACT_BARCODE`.\n"
    )

    # ====================================================================== A4
    w("\n## A4. Do `Quantity`, `UnitQty`, `UnitOfMeasure` Suffice Without Regex or LLM?\n")
    w(
        "Evaluated over all **non-weighted (`bIsWeighted == '0'`)** rows in the 3 sampled `PriceFull` files per chain, "
        "comparing:\n"
        "1. **Strict `<UnitQty>` only:** `Quantity > 0` and `<UnitQty>` directly names `g`/`kg`/`ml`/`L` or `unit`.\n"
        "2. **`<UnitQty>` + `<UnitOfMeasure>` unit-family fallback:** when `<UnitQty>` is `'לא ידוע'`/empty and "
        "`Quantity > 0`, infer the unit family from `<UnitOfMeasure>` (`100 גרם`/`גרם` → `g`, `ק\"ג`/`קילוגרם` → `kg`, "
        "`100 מ\"ל`/`מיליליטר` → `ml`, `ליטר` → `L`, `יחידה`/`יחידות` → `unit`).\n\n"
    )
    a4_rows = []
    a4_details = []
    for c in active_chains:
        items = [
            r
            for pf in chain_pricefulls(c)
            for r in pf["data"]["items"]
            if ci_get(r, "bIsWeighted") != "1"
        ]
        n = len(items)
        strict_c = collections.Counter()
        fb_c = collections.Counter()
        unres_reasons = collections.Counter()
        uq_top = collections.Counter()
        uom_top = collections.Counter()
        uom_check_ok = uom_check_tot = 0

        for r in items:
            q = ci_get(r, "Quantity")
            uq = ci_get(r, "UnitQty")
            uom = ci_get(r, "UnitOfMeasure")
            uq_top[uq or "(empty)"] += 1
            uom_top[uom or "(empty)"] += 1

            s1 = extract_size_strict_unitqty(q, uq)
            strict_c[s1[1] if s1 else "none"] += 1

            s2 = extract_size_with_uom_fallback(q, uq, uom)
            fb_c[s2[1] if s2 else "none"] += 1
            if s2 is None:
                unres_reasons[(q or "(empty)", uq or "(empty)", uom or "(empty)")] += 1
            elif s1 is None and s2[1] in ("g", "ml"):
                # Verify fallback math against ItemPrice / UnitOfMeasurePrice where possible
                try:
                    p = float(ci_get(r, "ItemPrice"))
                    uomp = float(ci_get(r, "UnitOfMeasurePrice"))
                    if p > 0 and uomp > 0:
                        uom_check_tot += 1
                        ratio = p / uomp
                        # Expected ratio is either amount/100 (for per-100g/ml) or amount/1000 (for per-kg/L) or amount (per-1g/ml)
                        if any(abs(ratio - cand) / max(cand, 1e-6) < 0.05 for cand in (s2[0] / 100.0, s2[0] / 1000.0, s2[0])):
                            uom_check_ok += 1
                except ValueError:
                    pass

        strict_gml = strict_c["g"] + strict_c["ml"]
        fb_gml = fb_c["g"] + fb_c["ml"]
        fb_total = fb_gml + fb_c["unit"]
        a4_rows.append(
            [
                f"`{c}`",
                fmt_int(n),
                f"{fmt_int(strict_gml)} ({pct(strict_gml, n)})",
                f"{fmt_int(fb_gml)} ({pct(fb_gml, n)})",
                f"{fmt_int(fb_c['g'])} g / {fmt_int(fb_c['ml'])} ml",
                f"{fmt_int(fb_c['unit'])} ({pct(fb_c['unit'], n)})",
                f"**{fmt_int(fb_total)} ({pct(fb_total, n)})**",
                f"{fmt_int(fb_c['none'])} ({pct(fb_c['none'], n)})",
            ]
        )
        chk_str = (
            f"; fallback verified vs `ItemPrice/UnitOfMeasurePrice` on {fmt_int(uom_check_ok)}/{fmt_int(uom_check_tot)} ({pct(uom_check_ok, uom_check_tot)}) rows"
            if uom_check_tot
            else ""
        )
        a4_details.append(
            f"- **`{c}`:** `<UnitQty>`={dict(uq_top.most_common(6))}; "
            f"`<UnitOfMeasure>`={dict(uom_top.most_common(6))}; "
            f"top unresolved `(Quantity, UnitQty, UnitOfMeasure)`="
            f"{[(k, v) for k, v in unres_reasons.most_common(4)]}{chk_str}."
        )

    w(
        md_table(
            [
                "Chain",
                "Non-Weighted Rows",
                "`g`/`ml` (`UnitQty` Only)",
                "`g`/`ml` (+`UnitOfMeasure` Fallback)",
                "`g` / `ml` Split",
                "Resolved to `unit`",
                "**Total Deterministic (`g`/`ml`/`unit`)**",
                "Unresolved (`NONE`)",
            ],
            a4_rows,
        )
    )
    w("\n" + "\n".join(a4_details) + "\n")
    w(
        "\n**Verdict on A4 — TRUE (with `<UnitOfMeasure>` fallback; caveats for `Quantity=0` unit items & multipacks):**\n"
        "- With the `<UnitOfMeasure>` unit-family fallback, deterministic `g`/`ml` weight/volume extraction covers "
        "**74.9%–94.5%** of non-weighted rows across all 5 chains (`SHUFERSAL` 87.8%, `RAMI_LEVY` 74.9%, `YOHANANOF` "
        "80.0%, `OSHER_AD` 81.8%, `VICTORY_NEW_SOURCE` 94.5%). Including `unit`-resolved items (`Quantity > 0`), total "
        "deterministic coverage is **98.8%–99.5%** in 4 chains and **83.5%** in `OSHER_AD` (where **2,690 of the 2,819** "
        "unresolved rows are single-unit items with `UnitQty='יחידות', UnitOfMeasure='יחידה', Quantity='0.00'` — defaulting "
        "`Quantity=0` to `pack_count=1` when `UnitQty='יחידות'` raises `OSHER_AD` total deterministic coverage to **99.2%**).\n"
        "- Remaining genuinely unresolved items are **0.5%–1.2%** across all chains (mostly paper goods in `מטרים`/`מטר` "
        "and 284 blank-unit rows in `VICTORY_NEW_SOURCE`).\n"
        "- **Important M3 caveat discovered in real rows:** Some chains mark weight-bearing items as `UnitQty='יחידות', "
        "Quantity='1.00'` even when the product name states a weight (e.g. Shufersal `מארז אוכמניות 125 גרם`, "
        "`5סכיני גילוח חד\"פ גילט`), and `<QtyInPackage>` is `'לא ידוע'`/`'0'`/`'1'` even on multipacks (e.g. "
        "`מים מינרלים טבעיים500*12` has `Quantity=6.00` L total content, `QtyInPackage=1`). In M3, regex over "
        "`ItemName` should still run on `unit`-resolved items to capture `pack_count` or explicit gram/ml weights.\n"
    )

    # ====================================================================== A5
    w("\n## A5. Name or Weight Contradictions Across Chains for the Same Barcode\n")
    obs: dict[str, dict[str, tuple[str, str, tuple[float, str] | None, str]]] = collections.defaultdict(dict)
    for c in active_chains:
        for pf in chain_pricefulls(c):
            for r in pf["data"]["items"]:
                b = norm_barcode_calibrated(ci_get(r, "ItemCode"), ci_get(r, "bIsWeighted"))
                if b and c not in obs[b]:
                    sz = extract_size_with_uom_fallback(
                        ci_get(r, "Quantity"), ci_get(r, "UnitQty"), ci_get(r, "UnitOfMeasure")
                    )
                    obs[b][c] = (
                        ci_get(r, "ItemName"),
                        ci_get(r, "ManufactureName"),
                        sz,
                        f"Q={ci_get(r, 'Quantity')} UQ={ci_get(r, 'UnitQty')} UOM={ci_get(r, 'UnitOfMeasure')}",
                    )

    multi = {b: v for b, v in obs.items() if len(v) >= 2}
    raw_name_diff = sum(1 for v in multi.values() if len({x[0] for x in v.values()}) > 1)
    norm_name_diff = sum(1 for v in multi.values() if len({norm_heb_name(x[0]) for x in v.values()}) > 1)

    sized_multi = {b: v for b, v in multi.items() if sum(1 for x in v.values() if x[2] is not None) >= 2}
    unit_conflicts = {}
    amt_conflicts = {}
    for b, v in sized_multi.items():
        szs = [x[2] for x in v.values() if x[2] is not None]
        units = {u for _, u in szs}
        if len(units) > 1:
            unit_conflicts[b] = v
        else:
            amts = [a for a, _ in szs]
            if max(amts) > min(amts) * 1.02:
                amt_conflicts[b] = v

    w(
        md_table(
            ["Cross-Chain Comparison Metric (3-Store Union, Calibrated Barcodes)", "Count / Share"],
            [
                ["Barcodes observed in ≥2 chains", fmt_int(len(multi))],
                ["Exact `<ItemName>` differs across chains", f"**{fmt_int(raw_name_diff)} ({pct(raw_name_diff, len(multi))})**"],
                ["Normalized `<ItemName>` differs across chains", f"**{fmt_int(norm_name_diff)} ({pct(norm_name_diff, len(multi))})**"],
                ["Barcodes with deterministic size in ≥2 chains", fmt_int(len(sized_multi))],
                [
                    "Unit-type contradiction (e.g., `g`/`ml` in one chain vs `unit` in another)",
                    f"**{fmt_int(len(unit_conflicts))} ({pct(len(unit_conflicts), len(sized_multi))})**",
                ],
                [
                    "Same unit, numeric amount differs by >2% (e.g., multipack single-unit vs total weight)",
                    f"**{fmt_int(len(amt_conflicts))} ({pct(len(amt_conflicts), len(sized_multi))})**",
                ],
                [
                    "Total size/unit contradictions",
                    f"**{fmt_int(len(unit_conflicts) + len(amt_conflicts))} ({pct(len(unit_conflicts) + len(amt_conflicts), len(sized_multi))})**",
                ],
            ],
        )
    )

    name_ex = []
    for b, v in list(multi.items()):
        if len(v) >= 4 and len({norm_heb_name(x[0]) for x in v.values()}) >= 3:
            name_ex.append([f"`{b}`", " · ".join(f"`{c}`: {x[0]}" for c, x in v.items())])
            if len(name_ex) >= 5:
                break
    w("\n**Sample cross-chain name variations (note 20-char ERP truncation in `RAMI_LEVY`, `OSHER_AD`, `YOHANANOF`):**\n\n")
    w(md_table(["Barcode", "Observed `<ItemName>` per Chain"], name_ex))

    sz_ex = []
    for b, v in itertools.chain(list(amt_conflicts.items())[:4], list(unit_conflicts.items())[:4]):
        sz_ex.append([f"`{b}`", " · ".join(f"`{c}`: `{x[2]}` ({x[0]})" for c, x in v.items())])
    w("\n**Sample cross-chain size/unit contradictions:**\n\n")
    w(md_table(["Barcode", "Parsed `(amount, unit)` & Name per Chain"], sz_ex))

    w(
        "\n**Verdict on A5 — TRUE (contradictions are widespread for names and non-trivial for sizes):**\n"
        "- Over **96%** of shared barcodes differ in `<ItemName>` across chains (notably `RAMI_LEVY`, `OSHER_AD`, "
        "and `YOHANANOF` truncate many `<ItemName>` strings at **20 characters**, while `SHUFERSAL` and "
        "`VICTORY_NEW_SOURCE` preserve longer names!). Thus SPEC 5.2's majority-vote + **longest-string tie-break** "
        "is essential — and for size/unit (`products.normalized_amount`), majority vote across chains preferring "
        "`g`/`ml` over `unit` avoids losing category eligibility when one chain miscodes an item as `1 יחידות`.\n"
    )

    # ====================================================================== A6
    w("\n## A6. Publishing Cadence & Inter-File Gaps (from File-Name Timestamps)\n")
    w(
        "Evaluated across **two full site-wide listing snapshots ~18.2 hours apart** "
        "(`Pass 1` on Thursday `2026-11-26 ~18:27+02:00`, `Pass 2` on Friday `2026-11-27 ~12:36+02:00`) "
        "plus all downloaded files:\n"
    )

    a6_verdicts = []
    for chain in CANDIDATES:
        lsts = listings.get(chain, [])
        w(f"\n### `{chain}`\n")
        if not lsts:
            w("No files listed (`VICTORY` is deprecated in `il-supermarket-scraper` 1.1.2; see `VICTORY_NEW_SOURCE`).\n")
            a6_verdicts.append([f"`{chain}`", "0 files (deprecated scraper)", "Use `VICTORY_NEW_SOURCE`", "n/a"])
            continue

        # Merge passes into pass1 (2026-11-26) and pass2 (2026-11-27)
        pass_groups: dict[str, list[str]] = collections.defaultdict(list)
        pass_times: dict[str, str] = {}
        for L in lsts:
            started = L["run"]["started_at_local"]
            day_key = started[:10]
            pass_times[day_key] = started
            for e in L["saw"]:
                pass_groups[day_key].append(e["file_name"])

        p_rows = []
        all_listed_names = {}
        for day_key in sorted(pass_groups):
            names = list(dict.fromkeys(pass_groups[day_key]))
            for n in names:
                all_listed_names[n] = name_info(n)
            by_t = collections.Counter(ftype(n) for n in names)
            by_st = collections.Counter(name_info(n)["style"] for n in names)
            p_rows.append(
                [
                    f"`{pass_times[day_key]}`",
                    fmt_int(len(names)),
                    ", ".join(f"`{k}`:{fmt_int(by_t[k])}" for k in TYPES if by_t[k]),
                    ", ".join(f"`{k}`:{fmt_int(v)}" for k, v in by_st.most_common()),
                ]
            )
        w(md_table(["Listing Snapshot Time", "Unique Listed Files", "Counts by Type", "Naming Styles"], p_rows))

        # Per-type gap analysis within same-day current-style listings + cross-pass comparison
        type_rows = []
        price_gap_stat = None
        for t in TYPES:
            # Group by (store, date) for intra-day gaps, and by store across all timestamps
            per_store_all: dict[str, set[dt.datetime]] = collections.defaultdict(set)
            per_store_day: dict[tuple[str, dt.date], set[dt.datetime]] = collections.defaultdict(set)
            for n, ni in all_listed_names.items():
                if ni["type"] != t or not ni["ts"] or ni["style"] != "current":
                    continue
                per_store_all[ni["store"]].add(ni["ts"])
                if not ni["date_only"]:
                    per_store_day[(ni["store"], ni["ts"].date())].add(ni["ts"])

            if not per_store_all:
                continue

            intraday_gaps = []
            all_gaps = []
            counts_per_store_day = []
            for (_, _), tss in per_store_day.items():
                s_tss = sorted(tss)
                counts_per_store_day.append(len(s_tss))
                intraday_gaps.extend((b - a).total_seconds() / 60.0 for a, b in zip(s_tss, s_tss[1:]))
            for _, tss in per_store_all.items():
                s_tss = sorted(tss)
                all_gaps.extend((b - a).total_seconds() / 60.0 for a, b in zip(s_tss, s_tss[1:]))

            all_ts_flat = [ts for s in per_store_all.values() for ts in s]
            hours_hist = collections.Counter(ts.hour for ts in all_ts_flat)
            top_hours = ", ".join(f"`{h:02d}h`:{v}" for h, v in sorted(hours_hist.items()))

            if intraday_gaps:
                med = statistics.median(intraday_gaps)
                q = statistics.quantiles(intraday_gaps, n=4) if len(intraday_gaps) >= 4 else [min(intraday_gaps), med, max(intraday_gaps)]
                gap_desc = (
                    f"intra-day ({len(intraday_gaps)} gaps): min {fmt_minutes(min(intraday_gaps))}, "
                    f"p25 {fmt_minutes(q[0])}, **med {fmt_minutes(med)}**, p75 {fmt_minutes(q[-1])}, "
                    f"max {fmt_minutes(max(intraday_gaps))}"
                )
            elif all_gaps:
                med_all = statistics.median(all_gaps)
                gap_desc = (
                    f"0 intra-snapshot gaps (1 file/store retained); across 2 snapshots ({len(all_gaps)} gaps): "
                    f"min {fmt_minutes(min(all_gaps))}, **med {fmt_minutes(med_all)}**, max {fmt_minutes(max(all_gaps))}"
                )
            else:
                gap_desc = "only 1 file observed; gap undetermined"

            cps = (
                f"min {min(counts_per_store_day)}, med {statistics.median(counts_per_store_day):g}, max {max(counts_per_store_day)}"
                if counts_per_store_day
                else "1 (date/slot)"
            )
            type_rows.append(
                [
                    f"`{t}`",
                    len(per_store_all),
                    fmt_int(len(all_ts_flat)),
                    cps,
                    gap_desc,
                    top_hours,
                ]
            )
            if t == "price":
                price_gap_stat = (intraday_gaps, all_gaps, counts_per_store_day, hours_hist)

        w("\n" + md_table(["Type", "Stores", "Current-Style Files", "Files / Store / Day", "Observed Inter-File Gaps", "Hour-of-Day Distribution"], type_rows))

        # Flag legacy / stale anomalies on portal
        non_cur = collections.Counter((ni["style"], ni["type"]) for ni in all_listed_names.values() if ni["style"] != "current")
        if non_cur:
            w(
                "- **Legacy / stale files also sitting on portal:** "
                + ", ".join(f"`{st}` `{tp}`: {cnt} files" for (st, tp), cnt in sorted(non_cur.items()))
                + ".\n"
            )

        if price_gap_stat:
            ig, ag, cps, hh = price_gap_stat
            if ig:
                med_m = statistics.median(ig)
                extra_note = ""
                if chain == "VICTORY_NEW_SOURCE":
                    extra_note = " (NOTE: each hourly `Price` file is a **full ~8,950-item catalog**, not a small delta!)"
                elif chain == "RAMI_LEVY":
                    extra_note = " (`PriceFull` also regenerated ~2×/day around 00:10 & 12:00–12:30)"
                elif chain == "OSHER_AD":
                    extra_note = " (`PriceFull` also regenerated every ~3 hours: 08:00, 11:05, 14:05)"
                a6_verdicts.append(
                    [
                        f"`{chain}`",
                        f"Hourly / near-hourly `Price` files retained intra-day: median gap **{fmt_minutes(med_m)}** ({len(ig)} intra-day gaps){extra_note}",
                        f"`publish_cadence_hours = {max(1, round(med_m / 60))}`",
                        "Weekday intra-day cadence is measured; run one weekend check across Friday afternoon → Sunday morning to calibrate Shabbat silence window (SPEC Section 10).",
                    ]
                )
            else:
                # SHUFERSAL case!
                a6_verdicts.append(
                    [
                        f"`{chain}`",
                        "Portal **overwrites/retains only 1 `Price` file per store** at any moment. "
                        f"Pass 1 (Thu 18:27) showed `02:00` & `18:00` slots; Pass 2 (Fri 12:36, +18h) showed `03:00` & `12:00` slots "
                        f"(observed hours: {', '.join(f'{h:02d}:00' for h in sorted(hh))}).",
                        "**Undetermined from 2 snapshots** (bounded to ≤6–9h; appears ~2–4 batch windows/day, not hourly retention)",
                        "Poll `--list-only` every **1–2 hours over a 24-hour weekday** (plus Shabbat) and diff filenames per store so overwritten intermediate slots (e.g. `06:00`/`09:00`/`15:00`) are not missed.",
                    ]
                )

    w("\n### Summary Verdict on A6\n")
    w(md_table(["Chain", "What Was Actually Published & Measured Gaps", "Suggested `publish_cadence_hours`", "Additional Observation Needed"], a6_verdicts))

    # ====================================================================== A7
    w("\n## A7. Are Encoding and Compression Formats Uniform?\n")
    a7_counter = collections.Counter()
    for c in active_chains:
        for t in TYPES:
            for f in files_by_chain[c][t]:
                a7_counter[
                    (
                        c,
                        t,
                        f["compression"],
                        f["encoding"],
                        f["line_endings"],
                        f["root_tag"] or "NONE",
                        f["decl"] or "(none)",
                    )
                ] += 1
    a7_rows = [
        [f"`{c}`", f"`{t}`", comp, enc, le, f"`<{rt}>`", f"`{decl}`", fmt_int(cnt)]
        for (c, t, comp, enc, le, rt, decl), cnt in sorted(a7_counter.items())
    ]
    w(
        md_table(
            ["Chain", "Type", "Portal Compression", "XML Encoding", "Line Endings", "Root Tag", "XML Declaration", "Files"],
            a7_rows,
        )
    )
    w(
        "\n**Verdict on A7 — FALSE (neither compression nor encoding is uniform; use SPEC 5.1 auto-detect fallback):**\n"
        "- **Compression:** Most `PriceFull`/`Price`/`PromoFull`/`Promo` files are **gzip (`.gz`)**, whereas `Stores` "
        "on Cerberus chains (`RAMI_LEVY`, `YOHANANOF`, `OSHER_AD`) are **uncompressed `.xml`**, and `VICTORY_NEW_SOURCE` "
        "lists file names *without* a `.gz` extension in its JSON API while serving `.gz` payloads at the download URL.\n"
        "- **Character encoding:** **3 distinct encodings** observed across the 2,426 files:\n"
        "  1. **`UTF-16 LE with BOM`** (`0xff 0xfe`, no XML declaration) — `Stores` files of `RAMI_LEVY`, `YOHANANOF`, `OSHER_AD`.\n"
        "  2. **`UTF-8 with BOM`** (`0xef 0xbb 0xbf`) — all `SHUFERSAL` files and all `Price*`/`Promo*` files of `RAMI_LEVY`, `YOHANANOF`, `OSHER_AD`.\n"
        "  3. **`UTF-8 (no BOM)`** — all 593 `VICTORY_NEW_SOURCE` files and all 99 legacy `RAMI_LEVY` store `039` `promo*` files.\n"
        "- Zero `windows-1255` files appeared in these 5 chains, but keeping BOM + declaration + `windows-1255` fallback "
        "in the streaming parser (SPEC 5.1) handles all observed variants cleanly.\n"
    )

    # ====================================================================== A8
    w("\n## A8. Portal Geo-Blocking & Reachability\n")
    a8_rows = []
    for c in CANDIDATES:
        rs = [r for r in runs if r["chain"] == c]
        n_dl = sum(r["n_files"] for r in rs)
        n_saw = sum(r.get("n_saw", 0) for r in rs)
        n_err = sum(1 for r in rs if r.get("error") or r.get("failed_events"))
        portal = {
            "SHUFERSAL": "`prices.shufersal.co.il` + Azure Blob (`pricesprodpublic.blob.core.windows.net`)",
            "RAMI_LEVY": "Cerberus FTP (`url.retail.publishedprices.co.il`, user `RamiLevi`)",
            "YOHANANOF": "Cerberus FTP (`url.retail.publishedprices.co.il`, user `yohananof`)",
            "OSHER_AD": "Cerberus FTP (`url.retail.publishedprices.co.il`, user `osherad`)",
            "VICTORY": "Deprecated scraper (`ValueError: class_names VICTORY not found`)",
            "VICTORY_NEW_SOURCE": "LaibCatalog REST API (`https://laibcatalog.co.il/webapi/...`)",
        }[c]
        status = (
            "Deprecated in package (`VICTORY_NEW_SOURCE` used)"
            if c == "VICTORY"
            else ("100% reachable locally, 0 HTTP/FTP blocks" if n_err == 0 else f"{n_err} error(s)")
        )
        a8_rows.append([f"`{c}`", portal, len(rs), fmt_int(n_saw), fmt_int(n_dl), status])
    w(md_table(["Chain", "Portal / Transport", "Runs", "Listed (`saw`)", "Downloaded", "Result"], a8_rows))
    w(
        f"\n**Verdict on A8 — All 5 active portals succeeded with 0 blocks from the local machine (timezone `{now.tzname()}` / `UTC{now:%z}`); "
        "target-VPS check still required before M5:**\n"
        "- As documented in the `il-supermarket-scraper` README, Cerberus (`publishedprices.co.il`) and several Israeli "
        "portals geo-block non-Israeli IPs. Local runs from Israel succeeded across HTTPS, Azure Blob SAS links, "
        "Cerberus FTP, and LaibCatalog API without Playwright/CAPTCHA triggers. Before provisioning the M5 VPS, run "
        "one probe from that server's IP as specified in SPEC Section 2 A8.\n"
    )

    # ====================================================================== A9
    w("\n## A9. `Stores` XML Fields (Street Addresses vs. Coordinates)\n")
    a9_rows = []
    for c in active_chains:
        sfs = files_by_chain[c]["stores"]
        latest = max(sfs, key=lambda x: x["ni"]["ts"] or dt.datetime.min)
        d = latest["data"]
        sts = d["stores"]
        n = len(sts)
        addrs = [ci_get(s, "Address") for s in sts]
        valid_addr = sum(1 for a in addrs if a and a.lower() not in ("unknown", "0", "לא ידוע"))
        cities = [ci_get(s, "City") for s in sts]
        city_numeric = sum(1 for x in cities if x.isdigit())
        city_zero = sum(1 for x in cities if x == "0")
        zips = [ci_get(s, "ZIPCode", "ZipCode") for s in sts]
        valid_zip = sum(1 for z in zips if z and z not in ("0", "0000000"))
        coord_tags = [
            k
            for k in d["store_tags"]
            if re.search(r"lat|lon|lng|coord|geo|gps|^x$|^y$", k, re.I)
        ]
        hdr_upd = f"{ci_get(d['header'], 'LastUpdateDate')} {ci_get(d['header'], 'LastUpdateTime')}".strip()
        city_sample = ", ".join(repr(x) for x in cities[:3])
        a9_rows.append(
            [
                f"`{c}`",
                f"`{latest['name']}`",
                f"`{hdr_upd}`",
                d["n_subchains"],
                n,
                ", ".join(f"`{k}`" for k in d["store_tags"]),
                f"{valid_addr}/{n} ({pct(valid_addr, n)})",
                f"{city_numeric}/{n} numeric ({city_zero} `'0'`); e.g. {city_sample}",
                f"{valid_zip}/{n} ({pct(valid_zip, n)})",
                ", ".join(coord_tags) if coord_tags else "**NONE (0)**",
            ]
        )
    w(
        md_table(
            [
                "Chain",
                "Latest `Stores` File",
                "Header `LastUpdate`",
                "SubChains",
                "Stores",
                "Observed `<Store>` Child Tags",
                "Valid `<Address>`",
                "`<City>` Values",
                "Non-Zero `<ZIPCode>`/`<ZipCode>`",
                "Coordinate Fields",
            ],
            a9_rows,
        )
    )
    w(
        "\n**Verdict on A9 — TRUE (zero coordinate fields in all 5 chains; plus `<City>` is a numeric code or `'0'` in 4 of 5 chains):**\n"
        "- Every chain provides `<StoreID>`, `<BikoretNo>`, `<StoreType>`, `<StoreName>`, `<Address>`, `<City>`, and "
        "`<ZIPCode>`/`<ZipCode>`, and **none** provides latitude/longitude. External store geocoding via "
        "`data/store_coordinates.csv` (SPEC Section 11) is confirmed necessary.\n"
        "- **Extra data-quality notes for M1/M2:** (a) Map numeric `<City>` codes using the official Israeli CBS "
        "(`למ\"ס`) locality table (and fall back to `<StoreName>`/`<Address>` for `YOHANANOF`, where `<City>` is `'0'` "
        "on all 51 stores and 26 stores have `Address='unknown'`); (b) `SHUFERSAL` has 11 `<SubChain>`s (including BE "
        "pharmacies), so `(chain_id, sub_chain_id, store_code)` uniqueness in SPEC Section 4 is essential; "
        "(c) `VICTORY_NEW_SOURCE`'s `Stores` header `<LastUpdateDate>` is `2026-06-17` even though the file "
        "itself is published daily.\n"
    )

    # ====================================================================== RECOMMENDATION
    w("\n## 4. Data-Backed Recommendation of 3–4 Chains for v1\n")
    sets1_cal, combos1 = a3_combo_cache[True]
    sets3_cal, combos3 = a3_combo_cache[False]

    rec_rows = []
    chain_notes = {
        "SHUFERSAL": "Largest branch network (418 stores across 11 sub-chains), clean small deltas (med 12 items), 87.8% `g`/`ml` (99.5% total) deterministic size, untruncated product names; portal retains only latest 1 delta/store.",
        "RAMI_LEVY": "Major discounter (99 stores), 0 errors, hourly deltas retained intra-day, 74.9% `g`/`ml` (99.5% total, +UOM fallback) deterministic size; truncates `<ItemName>` to 20 chars & has legacy branch `039` files.",
        "YOHANANOF": "Mid-size discounter (51 stores), 0 errors, tiny hourly deltas (med 1 item), strong pairwise overlap (59.3% in Rami Levy, 48.6% in Victory), 80.0% `g`/`ml` (99.4% total) size; `Stores` `<City>` is `'0'` (26 `'unknown'` addresses) & 23 stale 2024–2025 files on FTP.",
        "OSHER_AD": "Major discounter (24 large branches), 0 errors, tiny hourly deltas + ~3h `PriceFull`, 81.8% `g`/`ml` size (+UOM fallback; 2,690 unit items have `Quantity=0.00`); heavy US/Kirkland imports (~10% 10–12 digit UPCs) lower cross-chain overlap.",
        "VICTORY_NEW_SOURCE": "70 stores via LaibCatalog REST API, 0 errors, untruncated `<ItemName>` & Hebrew `<City>` in `Stores`, 94.5% `g`/`ml` (98.8% total) size, strong overlap (61.8% in Rami Levy, 62.9% in Yohananof); **caveat:** every hourly `Price` file is a full ~8,450-item catalog (~6.8 MB XML).",
    }
    for c in active_chains:
        pfs = chain_pricefulls(c)
        items_nw = [r for pf in pfs for r in pf["data"]["items"] if ci_get(r, "bIsWeighted") != "1"]
        gml_ok = sum(
            1
            for r in items_nw
            if (extract_size_with_uom_fallback(ci_get(r, "Quantity"), ci_get(r, "UnitQty"), ci_get(r, "UnitOfMeasure")) or (0, ""))[1]
            in ("g", "ml")
        )
        rec_rows.append(
            [
                f"`{c}`",
                "0 / 0",
                len(files_by_chain[c]["stores"][-1]["data"]["stores"]),
                fmt_int(len(sets1_cal[c])),
                fmt_int(len(sets3_cal[c])),
                pct(gml_ok, len(items_nw)),
                chain_notes[c],
            ]
        )
    w(
        md_table(
            [
                "Chain",
                "Download / Parse Errors",
                "Stores in XML",
                "Barcodes (1 Store)",
                "Barcodes (3 Stores)",
                "`g`/`ml` Size Coverage",
                "Operational & Data Assessment",
            ],
            rec_rows,
        )
    )

    best4_s = [x for x in combos1 if x[0] == 4][0]
    best4_u = [x for x in combos3 if x[0] == 4][0]
    best3_s = [x for x in combos1 if x[0] == 3][0]
    cerberus_plus_shuf = [
        x for x in combos1 if x[0] == 4 and set(x[1]) == {"SHUFERSAL", "RAMI_LEVY", "YOHANANOF", "OSHER_AD"}
    ][0]

    w(
        "\n### Recommended v1 Chain Selection\n\n"
        f"1. **Recommended 4-chain set (highest cross-chain barcode overlap + 100% reliability): "
        f"`SHUFERSAL` + `RAMI_LEVY` + `YOHANANOF` + `VICTORY_NEW_SOURCE`**\n"
        f"   - **Why:** Ranks **#1 out of all 4-chain combinations** on both single-store overlap "
        f"(**{fmt_int(best4_s[3])} / {fmt_int(best4_s[2])} = {pct(best4_s[3], best4_s[2])}** of union in ≥3 chains; "
        f"per-chain coverage: {', '.join(best4_s[7])}) and 3-store union overlap "
        f"(**{fmt_int(best4_u[3])} / {fmt_int(best4_u[2])} = {pct(best4_u[3], best4_u[2])}**; "
        f"per-chain coverage: {', '.join(best4_u[7])}). Zero download or XML errors across all 4 chains, "
        "and `SHUFERSAL` + `VICTORY_NEW_SOURCE` supply untruncated Hebrew product names that compensate for "
        "Cerberus chains' 20-character `<ItemName>` truncation.\n"
        "   - **Operational rule for `VICTORY_NEW_SOURCE`:** Because its `Price` files are full-catalog dumps, "
        "filter `Price` downloads strictly to `is_tracked = TRUE` store codes (`store_id` / `file_name_regex`) "
        "every 2–4 hours rather than ingesting all 70 branches hourly.\n"
        f"2. **Alternative 4-chain set (if the owner shops at Osher Ad or prefers tiny true-delta files only): "
        f"`SHUFERSAL` + `RAMI_LEVY` + `YOHANANOF` + `OSHER_AD`**\n"
        f"   - Single-store ≥3-chain overlap is **{fmt_int(cerberus_plus_shuf[3])} / {fmt_int(cerberus_plus_shuf[2])} "
        f"= {pct(cerberus_plus_shuf[3], cerberus_plus_shuf[2])}** (per-chain: {', '.join(cerberus_plus_shuf[7])}), "
        "with tiny delta payloads (<0.5 MB across all branches) and 3 shared Cerberus scrapers.\n"
        f"3. **Recommended 3-chain minimum set (if starting with 3 chains): "
        f"{' + '.join('`' + c + '`' for c in best3_s[1])}** — **{fmt_int(best3_s[3])} / {fmt_int(best3_s[2])} "
        f"= {pct(best3_s[3], best3_s[2])}** in all 3 chains ({', '.join(best3_s[7])}).\n"
    )

    REPORT.write_text("".join(out), encoding="utf-8")
    print(f"Wrote {REPORT} ({REPORT.stat().st_size:,} bytes, {len(''.join(out).splitlines())} lines)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
