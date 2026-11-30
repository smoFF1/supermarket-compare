#!/usr/bin/env python3
"""Phase 0 (M0) sample fetch driver.

Reads the most recent listing pass per chain (samples/_download_log/listings/,
produced by `download_phase0.py <CHAIN> --list-only ...`) and downloads, via
`download_phase0.py` (i.e. the documented ScarpingTask options
files_types / file_name_regex / limit):

  * the latest Stores file,
  * the latest PriceFull of 3 different stores,
  * every Price / Promo / PromoFull file of those 3 stores listed at run time,
  * all remaining Price / Promo / PromoFull files of the chain when the listed
    compressed volume of that type is <= VOLUME_CAP_BYTES, otherwise a capped
    sample (limit=GENERAL_LIMIT).

The chosen stores and the exact file names requested are written to
samples/_download_log/selection.json so the analysis can verify what was
requested vs. what actually arrived.

Usage:  python scripts/fetch_phase0_samples.py SHUFERSAL RAMI_LEVY ...
"""
from __future__ import annotations

import collections
import datetime
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "samples" / "_download_log"
LISTINGS = LOG_DIR / "listings"
CONSOLE = LOG_DIR / "console"
PY = sys.executable
DOWNLOADER = str(ROOT / "scripts" / "download_phase0.py")

N_STORES = 3
VOLUME_CAP_BYTES = 25 * 1024 * 1024   # listed (compressed) size above which a type is capped
GENERAL_LIMIT = 40                    # cap used for large types

# Current-style name: <Type><chain13>-<sub>-<store>-<YYYYMMDD>-<HHMMSS>[.ext]
NAME_RE = re.compile(
    r"^(?P<type>[A-Za-z]+)(?P<chain>\d{13})-(?P<sub>\d+)-(?P<store>\d+)-"
    r"(?P<date>\d{8})-(?P<time>\d{4,6})(?:\.(?P<ext>\w+))?$"
)
TYPE_TO_FILTER = {
    "stores": "STORE_FILE",
    "pricefull": "PRICE_FULL_FILE",
    "price": "PRICE_FILE",
    "promofull": "PROMO_FULL_FILE",
    "promo": "PROMO_FILE",
}


def size_bytes(chain: str, size) -> float:  # noqa: ARG001
    """Listing sizes are bytes (web engines convert '12.4 KB' to bytes)."""
    return float(size or 0)


def latest_listing(chain: str) -> dict:
    """Merge all listing files of the most recent listing pass (runs within 30 min of the newest)."""
    files = sorted(LISTINGS.glob(f"{chain}_2*.json"))
    if not files:
        raise SystemExit(f"no listing for {chain}; run download_phase0.py {chain} --list-only first")

    def ts(p):
        return datetime.datetime.strptime(p.stem.split("_")[-1][:15], "%Y%m%dT%H%M%S")

    newest = ts(files[-1])
    use = [p for p in files if (newest - ts(p)).total_seconds() <= 1800]
    saw = []
    for p in use:
        saw += json.loads(p.read_text(encoding="utf-8"))["saw"]
    return {"saw": saw, "_file": ", ".join(p.name for p in use)}


def exact_regex(names: list[str]) -> str:
    return "^(?:" + "|".join(re.escape(n) for n in names) + ")$"


def plan(chain: str) -> dict:
    listing = latest_listing(chain)
    saw = listing["saw"]
    by_type = collections.defaultdict(list)
    for e in saw:
        name = e["file_name"]
        m = NAME_RE.match(name)
        prefix = re.match(r"[A-Za-z]+", name).group(0).lower()
        by_type[prefix].append((name, m, size_bytes(chain, e.get("size"))))

    # stores that have a current-style PriceFull and Price today
    today = max((m["date"] for t in ("pricefull",) for _, m, _ in by_type[t] if m), default=None)
    price_count = collections.Counter(
        m["store"] for _, m, _ in by_type["price"] if m and m["date"] == today and m["type"] == "Price")
    pf_stores = {m["store"] for _, m, _ in by_type["pricefull"]
                 if m and m["date"] == today and m["type"] == "PriceFull"}
    candidates = sorted((s for s in pf_stores if price_count[s] > 0),
                        key=lambda s: (-price_count[s], s))
    stores = candidates[:N_STORES]

    def latest_of(type_, store):
        items = [(n, m) for n, m, _ in by_type[type_] if m and m["store"] == store]
        return max(items, key=lambda x: (x[1]["date"], x[1]["time"]))[0] if items else None

    jobs = []
    stores_names = sorted(n for n, _, _ in by_type["stores"])
    if stores_names:
        jobs.append(("stores_latest", ["STORE_FILE"], exact_regex([stores_names[-1]]), None))
    pf = [latest_of("pricefull", s) for s in stores]
    jobs.append(("pricefull_3stores", ["PRICE_FULL_FILE"], exact_regex([n for n in pf if n]), None))

    requested = {"stores": stores_names[-1:] if stores_names else [], "pricefull": pf}
    for type_ in ("price", "promo", "promofull"):
        filt = TYPE_TO_FILTER[type_]
        store_files = [n for n, m, _ in by_type[type_] if m and m["store"] in stores]
        requested[type_ + "_3stores"] = store_files
        if store_files:
            jobs.append((f"{type_}_3stores", [filt], exact_regex(store_files), None))
        total = sum(sz for _, _, sz in by_type[type_])
        if total <= VOLUME_CAP_BYTES:
            jobs.append((f"{type_}_all", [filt], None, None))
        else:
            jobs.append((f"{type_}_capped{GENERAL_LIMIT}", [filt], None, GENERAL_LIMIT))

    return {
        "chain": chain,
        "listing_file": listing["_file"],
        "listing_date": today,
        "stores": stores,
        "store_price_file_counts": {s: price_count[s] for s in stores},
        "listed_counts": {t: len(v) for t, v in by_type.items()},
        "listed_bytes": {t: round(sum(sz for _, _, sz in v)) for t, v in by_type.items()},
        "requested": requested,
        "jobs": [{"tag": t, "types": ty, "regex": rx, "limit": lim} for t, ty, rx, lim in jobs],
    }


def run_jobs(p: dict) -> list:
    out = []
    for j in p["jobs"]:
        cmd = [PY, DOWNLOADER, p["chain"], "--types", *j["types"], "--tag", j["tag"]]
        if j["regex"]:
            cmd += ["--regex", j["regex"]]
        if j["limit"]:
            cmd += ["--limit", str(j["limit"])]
        log = CONSOLE / f"{p['chain']}.{j['tag']}.txt"
        with open(log, "w", encoding="utf-8") as fh:
            rc = subprocess.call(cmd, stdout=fh, stderr=subprocess.STDOUT, cwd=ROOT)
        out.append((p["chain"], j["tag"], rc))
        print(p["chain"], j["tag"], "exit", rc, flush=True)
    return out


def main() -> int:
    chains = sys.argv[1:]
    CONSOLE.mkdir(parents=True, exist_ok=True)
    plans = [plan(c) for c in chains]
    sel_file = LOG_DIR / "selection.json"
    existing = json.loads(sel_file.read_text(encoding="utf-8")) if sel_file.exists() else {}
    for p in plans:
        existing[p["chain"]] = p
        print(p["chain"], "stores", p["stores"], "jobs", [j["tag"] for j in p["jobs"]])
    sel_file.write_text(json.dumps(existing, ensure_ascii=False, indent=1), encoding="utf-8")
    with ThreadPoolExecutor(max_workers=len(plans)) as ex:
        results = [r for rs in ex.map(run_jobs, plans) for r in rs]
    bad = [r for r in results if r[2] != 0]
    print("non-zero exits:", bad)
    return 0


if __name__ == "__main__":
    sys.exit(main())
