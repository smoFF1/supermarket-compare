#!/usr/bin/env python3
"""Phase 0 (M0) sample downloader.

Thin wrapper around the documented `il_supermarket_scarper.ScarpingTask` API
(README options: enabled_scrapers, files_types, file_name_regex, limit,
output_configuration, status_configuration).

Each invocation runs ONE scraper for the requested file types, then moves the
downloaded files from a staging folder into samples/<CHAIN>/ keeping the file
names produced by the scraper. Every run is appended to
samples/_download_log/runs.jsonl (parameters, files, duration, errors).

Note: the scraper's DiskFileOutput always decompresses gz/zip payloads and
renames the file extension to `.xml` (see il_supermarket_scarper/utils/files/
gzip_utils.py::extract_if_compressed). The stem of the name (chain id, store id,
timestamp) is preserved.

Usage examples:
  python scripts/download_phase0.py SHUFERSAL --types STORE_FILE --limit 1
  python scripts/download_phase0.py SHUFERSAL --types PRICE_FULL_FILE --limit 3
  python scripts/download_phase0.py SHUFERSAL --types PRICE_FILE --regex '^Price7290027600007-0*(1|2|3)-'
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"
LOG_DIR = SAMPLES / "_download_log"
STATUS_DIR = LOG_DIR / "status"
STAGING = SAMPLES / "_staging"
LISTINGS = LOG_DIR / "listings"
NEVER_MATCH = r"(?!)"


def status_file(chain: str) -> Path:
    from il_supermarket_scarper.utils.scraping.folders_name import DumpFolderNames
    try:
        return STATUS_DIR / f"{DumpFolderNames[chain].value.lower()}.json"
    except KeyError:
        return STATUS_DIR / f"{chain.lower()}.json"


def read_events(chain: str) -> list:
    f = status_file(chain)
    if not f.exists():
        return []
    try:
        return json.loads(f.read_text(encoding="utf-8")).get("events", [])
    except Exception:  # noqa: BLE001
        return []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("chain", help="ScraperFactory name, e.g. SHUFERSAL")
    ap.add_argument("--types", nargs="+", required=True,
                    help="FileTypesFilters names, e.g. STORE_FILE PRICE_FULL_FILE")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--regex", default=None, help="file_name_regex (re.search)")
    ap.add_argument("--timeout", type=int, default=60 * 20)
    ap.add_argument("--tag", default="", help="free-text label stored in the run log")
    ap.add_argument("--list-only", action="store_true",
                    help="listing pass: use a never-matching file_name_regex so nothing is "
                         "downloaded, but every file listed on the site is recorded by the "
                         "scraper as a 'saw' event (name, link, size).")
    args = ap.parse_args()
    if args.list_only:
        args.regex = NEVER_MATCH

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    run_id = dt.datetime.now().strftime("%Y%m%dT%H%M%S%f")
    staging = STAGING / args.chain / run_id
    dest = SAMPLES / args.chain
    dest.mkdir(parents=True, exist_ok=True)

    record = {
        "run_id": run_id,
        "chain": args.chain,
        "types": args.types,
        "limit": args.limit,
        "regex": args.regex,
        "tag": args.tag,
        "started_at_local": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "files": [],
        "error": None,
    }
    t0 = time.time()
    n_events_before = len(read_events(args.chain))
    try:
        from il_supermarket_scarper import ScarpingTask

        task = ScarpingTask(
            enabled_scrapers=[args.chain],
            files_types=args.types,
            file_name_regex=args.regex,
            multiprocessing=1,
            output_configuration={"output_mode": "disk", "base_storage_path": str(staging)},
            status_configuration={"database_type": "json", "base_path": str(STATUS_DIR)},
            timeout_in_seconds=args.timeout,
        )
        task.start(limit=args.limit)
        task.join()
    except Exception as exc:  # noqa: BLE001 - we want the exact error in the log
        record["error"] = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"

    # move files into samples/<CHAIN>/
    if staging.exists():
        for f in sorted(p for p in staging.rglob("*") if p.is_file()):
            target = dest / f.name
            existed = target.exists()
            shutil.move(str(f), str(target))
            record["files"].append({"name": f.name, "bytes": target.stat().st_size,
                                    "overwrote_existing": existed})
        shutil.rmtree(staging, ignore_errors=True)

    # events produced by this run (saw / collected / downloaded / failed)
    new_events = read_events(args.chain)[n_events_before:]
    saw = [e for e in new_events if e.get("status") == "saw"]
    failed = [e for e in new_events if e.get("status") == "failed"]
    record["n_saw"] = len(saw)
    record["failed_events"] = failed
    if saw:
        LISTINGS.mkdir(parents=True, exist_ok=True)
        (LISTINGS / f"{args.chain}_{run_id}.json").write_text(
            json.dumps({"run": {k: record[k] for k in ("run_id", "chain", "types", "regex",
                                                       "started_at_local")},
                        "saw": saw}, ensure_ascii=False, indent=0), encoding="utf-8")

    record["duration_s"] = round(time.time() - t0, 1)
    record["n_files"] = len(record["files"])
    with open(LOG_DIR / "runs.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    print(json.dumps({k: v for k, v in record.items() if k != "files"}, ensure_ascii=False))
    for f in record["files"]:
        print("  ", f["name"], f["bytes"])
    return 0 if record["error"] is None else 1


if __name__ == "__main__":
    sys.exit(main())
