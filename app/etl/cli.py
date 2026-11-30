from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import re
import sys
from pathlib import Path

from lxml import etree

from app.config import get_settings
from app.db import get_psycopg_conn
from app.etl.downloader import IlSupermarketDownloader
from app.etl.loader import (
    ensure_chain,
    ingest_price_full_file,
    ingest_stores_file,
    load_store_coordinates_csv,
    sync_store_coordinates,
)
from app.etl.normalize import CHAINS_REGISTRY, parse_filename_published_at


def inspect_item_status(samples_dir: Path) -> dict[str, dict[str, dict[str, int]]]:
    """Inspect <ItemStatus> value counts per chain across PriceFull and Price files in samples/."""
    report: dict[str, dict[str, dict[str, int]]] = {}
    for chain_key in ["SHUFERSAL", "RAMI_LEVY", "YOHANANOF", "OSHER_AD", "VICTORY_NEW_SOURCE"]:
        cdir = samples_dir / chain_key
        if not cdir.is_dir():
            continue
        report[chain_key] = {}
        for kind in ("PriceFull", "Price"):
            files = sorted(
                p
                for p in cdir.glob("*.xml")
                if (
                    p.name.lower().startswith("pricefull")
                    if kind == "PriceFull"
                    else (p.name.lower().startswith("price") and not p.name.lower().startswith("pricefull"))
                )
            )
            counts: collections.Counter[str] = collections.Counter()
            for p in files:
                raw = p.read_bytes()
                txt = re.sub(r"^\s*<\?xml[^>]*\?>", "", raw.decode("utf-8-sig", errors="replace"))
                root = etree.fromstring(txt.encode("utf-8"), etree.XMLParser(recover=True, huge_tree=True))
                for it in root.findall(".//Item"):
                    val = (it.findtext("ItemStatus") or "").strip()
                    counts[val if val else "(empty)"] += 1
            report[chain_key][f"{kind} ({len(files)} files)"] = dict(counts)
    return report


def run_chain_pipeline(scraper_key: str, skip_download: bool = False) -> list[dict[str, object]]:
    settings = get_settings()
    coords_csv = settings.data_dir / "store_coordinates.csv"
    cbs_csv = settings.data_dir / "cbs_localities.csv"
    meta = CHAINS_REGISTRY[scraper_key]
    chain_id = str(meta["chain_id"])

    coords = load_store_coordinates_csv(coords_csv)
    tracked_codes = {sc for (cid, _, sc) in coords if cid == chain_id}

    downloader = IlSupermarketDownloader(raw_dir=settings.raw_dir)
    if not skip_download:
        downloader.download_stores(scraper_key)
        downloader.download_latest_price_full_for_stores(scraper_key, tracked_codes)

    chain_raw_dir = settings.raw_dir / scraper_key
    results: list[dict[str, object]] = []

    with get_psycopg_conn() as conn:
        ensure_chain(conn, scraper_key)
        sync_store_coordinates(conn, coords_csv)

        min_dt = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
        if chain_raw_dir.is_dir():
            stores_files = sorted(
                (p for p in chain_raw_dir.glob("Stores*") if p.is_file()),
                key=lambda p: (parse_filename_published_at(p.name) or min_dt, p.name),
            )
            if stores_files:
                out = ingest_stores_file(
                    conn, stores_files[-1], chain_id, cbs_csv=cbs_csv, coordinates_csv=coords_csv
                )
                results.append(out.__dict__)

            # Latest PriceFull file per tracked store in raw/<scraper_key>/
            pf_by_store: dict[str, Path] = {}
            for p in sorted(chain_raw_dir.glob("PriceFull*")):
                if not p.is_file():
                    continue
                m = re.match(r"^PriceFull\d{13}-\d+-(\d+)-", p.name, re.I)
                if not m:
                    continue
                sc = m.group(1).lstrip("0") or "0"
                if sc not in tracked_codes:
                    continue
                prev = pf_by_store.get(sc)
                if prev is None or (parse_filename_published_at(p.name) or min_dt) >= (
                    parse_filename_published_at(prev.name) or min_dt
                ):
                    pf_by_store[sc] = p

            for sc in sorted(pf_by_store):
                out = ingest_price_full_file(conn, pf_by_store[sc], chain_id)
                results.append(out.__dict__)

    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Supermarket Compare ETL CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run-chain", help="Download (unless --skip-download) and ingest Stores + tracked PriceFull")
    p_run.add_argument("--chain", default="RAMI_LEVY", choices=sorted(CHAINS_REGISTRY))
    p_run.add_argument("--skip-download", action="store_true")

    p_is = sub.add_parser("inspect-item-status", help="Inspect <ItemStatus> value counts across samples/")
    p_is.add_argument("--samples-dir", default="samples")

    args = ap.parse_args(argv)
    if args.cmd == "run-chain":
        outcomes = run_chain_pipeline(args.chain, skip_download=args.skip_download)
        print(json.dumps(outcomes, ensure_ascii=False, indent=2, default=str))
        failed = [o for o in outcomes if o["status"] == "FAILED"]
        return 1 if failed else 0
    if args.cmd == "inspect-item-status":
        rep = inspect_item_status(Path(args.samples_dir))
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
