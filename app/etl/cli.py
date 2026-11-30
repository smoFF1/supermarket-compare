from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import logging
import re
import sys
from pathlib import Path

from lxml import etree

from app.config import get_settings
from app.db import get_psycopg_conn
from app.etl.downloader import (
    PRICE_FULL_NAME_RE,
    PROMO_FULL_NAME_RE,
    IlSupermarketDownloader,
)
from app.etl.images import cache_product_images_to_disk
from app.etl.loader import (
    ensure_active_v1_chains,
    ensure_chain,
    ingest_price_full_file,
    ingest_promo_full_file,
    ingest_stores_file,
    load_store_coordinates_csv,
    sync_store_coordinates,
)
from app.etl.normalize import (
    CHAINS_REGISTRY,
    V1_ACTIVE_CHAINS,
    normalize_store_code,
    parse_filename_published_at,
)

logger = logging.getLogger(__name__)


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


def _latest_files_by_store(
    directory: Path,
    pattern: re.Pattern[str],
    expected_chain_id: str,
    tracked_codes: set[str],
) -> dict[str, Path]:
    min_dt = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
    best: dict[str, Path] = {}
    if not directory.is_dir():
        return best
    for p in sorted(directory.iterdir()):
        if not p.is_file():
            continue
        m = pattern.match(p.name)
        if not m or m["chain"] != expected_chain_id:
            continue
        sc = normalize_store_code(m["store"])
        if sc not in tracked_codes:
            continue
        prev = best.get(sc)
        if prev is None or (parse_filename_published_at(p.name) or min_dt, p.name) >= (
            parse_filename_published_at(prev.name) or min_dt,
            prev.name,
        ):
            best[sc] = p
    return best


def run_sync_stores(
    chains: tuple[str, ...] = V1_ACTIVE_CHAINS,
    skip_download: bool = False,
) -> list[dict[str, object]]:
    """Weekly Stores sync across target chains + coordinate sync."""
    settings = get_settings()
    coords_csv = settings.data_dir / "store_coordinates.csv"
    cbs_csv = settings.data_dir / "cbs_localities.csv"
    downloader = IlSupermarketDownloader(raw_dir=settings.raw_dir)
    min_dt = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
    results: list[dict[str, object]] = []

    with get_psycopg_conn() as conn:
        if set(chains) == set(V1_ACTIVE_CHAINS):
            ensure_active_v1_chains(conn)
        else:
            for sk in chains:
                ensure_chain(conn, sk)

    for scraper_key in chains:
        chain_id = str(CHAINS_REGISTRY[scraper_key]["chain_id"])
        if not skip_download:
            try:
                downloader.download_stores(scraper_key)
            except Exception as exc:  # noqa: BLE001
                results.append(
                    {
                        "chain_id": chain_id,
                        "file_name": f"{scraper_key}:Stores",
                        "file_type": "Stores",
                        "status": "FAILED",
                        "error_summary": f"DownloadError ({type(exc).__name__}): {exc}",
                    }
                )
                continue

        chain_raw_dir = settings.raw_dir / scraper_key
        stores_files = sorted(
            (p for p in chain_raw_dir.glob("Stores*") if p.is_file()) if chain_raw_dir.is_dir() else [],
            key=lambda p: (parse_filename_published_at(p.name) or min_dt, p.name),
        )
        if stores_files:
            with get_psycopg_conn() as conn:
                out = ingest_stores_file(
                    conn,
                    stores_files[-1],
                    chain_id,
                    cbs_csv=cbs_csv,
                    coordinates_csv=coords_csv,
                )
                results.append(out.__dict__)

    with get_psycopg_conn() as conn:
        sync_store_coordinates(conn, coords_csv)

    return results


def run_chain_pipeline(
    scraper_key: str,
    skip_download: bool = False,
    include_promos: bool = True,
    include_stores: bool = True,
) -> list[dict[str, object]]:
    settings = get_settings()
    coords_csv = settings.data_dir / "store_coordinates.csv"
    cbs_csv = settings.data_dir / "cbs_localities.csv"
    meta = CHAINS_REGISTRY[scraper_key]
    chain_id = str(meta["chain_id"])

    coords = load_store_coordinates_csv(coords_csv)
    tracked_codes = {sc for (cid, _, sc) in coords if cid == chain_id}

    with get_psycopg_conn() as conn:
        ensure_chain(conn, scraper_key)
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM stores WHERE chain_id = %s;", (chain_id,))
            existing_stores_cnt = int(cur.fetchone()[0])

    need_stores = include_stores or existing_stores_cnt == 0
    downloader = IlSupermarketDownloader(raw_dir=settings.raw_dir)
    results: list[dict[str, object]] = []

    if not skip_download:
        try:
            if need_stores:
                downloader.download_stores(scraper_key)
            if include_promos:
                downloader.download_daily_for_stores(scraper_key, tracked_codes)
            else:
                downloader.download_latest_price_full_for_stores(scraper_key, tracked_codes)
        except Exception as exc:  # noqa: BLE001
            results.append(
                {
                    "chain_id": chain_id,
                    "file_name": f"{scraper_key}:download",
                    "file_type": "Download",
                    "status": "FAILED",
                    "error_summary": f"{type(exc).__name__}: {exc}",
                }
            )

    chain_raw_dir = settings.raw_dir / scraper_key
    min_dt = dt.datetime.min.replace(tzinfo=dt.timezone.utc)

    with get_psycopg_conn() as conn:
        if need_stores and chain_raw_dir.is_dir():
            stores_files = sorted(
                (p for p in chain_raw_dir.glob("Stores*") if p.is_file()),
                key=lambda p: (parse_filename_published_at(p.name) or min_dt, p.name),
            )
            if stores_files:
                out = ingest_stores_file(
                    conn, stores_files[-1], chain_id, cbs_csv=cbs_csv, coordinates_csv=coords_csv
                )
                results.append(out.__dict__)

        sync_store_coordinates(conn, coords_csv)

        pf_by_store = _latest_files_by_store(
            chain_raw_dir, PRICE_FULL_NAME_RE, chain_id, tracked_codes
        )
        for sc in sorted(pf_by_store, key=lambda x: int(x) if x.isdigit() else x):
            out = ingest_price_full_file(conn, pf_by_store[sc], chain_id)
            results.append(out.__dict__)

        if include_promos:
            pr_by_store = _latest_files_by_store(
                chain_raw_dir, PROMO_FULL_NAME_RE, chain_id, tracked_codes
            )
            for sc in sorted(pr_by_store, key=lambda x: int(x) if x.isdigit() else x):
                out = ingest_promo_full_file(conn, pr_by_store[sc], chain_id)
                results.append(out.__dict__)

    return results


def run_cache_images(min_chains: int = 3, limit: int | None = None) -> dict[str, int]:
    """Download and cache studio packshots locally under <raw_dir>/_images/ for popular multi-chain products."""
    settings = get_settings()
    with get_psycopg_conn() as conn:
        with conn.cursor() as cur:
            sql = """
                WITH bc_chains AS (
                  SELECT sp.barcode, COUNT(DISTINCT s.chain_id) AS n_chains
                    FROM store_prices sp
                    JOIN stores s ON s.id = sp.store_id
                   WHERE s.is_tracked = TRUE
                   GROUP BY sp.barcode
                )
                SELECT p.barcode
                  FROM products p
                  JOIN bc_chains b ON b.barcode = p.barcode
                 WHERE p.image_checked_at IS NULL
                   AND b.n_chains >= %s
                 ORDER BY b.n_chains DESC, p.barcode ASC
            """
            params: list[object] = [min_chains]
            if limit is not None and limit > 0:
                sql += " LIMIT %s"
                params.append(limit)
            cur.execute(sql, params)
            target_bcs = [str(r[0]) for r in cur.fetchall()]
        return cache_product_images_to_disk(conn, settings.raw_dir, target_bcs)


def run_daily_pipeline(
    chains: tuple[str, ...] = V1_ACTIVE_CHAINS,
    skip_download: bool = False,
    with_stores: bool = False,
) -> list[dict[str, object]]:
    """Daily ingestion of PriceFull + PromoFull across all tracked v1 stores."""
    with get_psycopg_conn() as conn:
        if set(chains) == set(V1_ACTIVE_CHAINS):
            ensure_active_v1_chains(conn)
        else:
            for sk in chains:
                ensure_chain(conn, sk)

    all_outcomes: list[dict[str, object]] = []
    for scraper_key in chains:
        logger.info("Starting daily pipeline for %s", scraper_key)
        outcomes = run_chain_pipeline(
            scraper_key,
            skip_download=skip_download,
            include_promos=True,
            include_stores=with_stores,
        )
        all_outcomes.extend(outcomes)
    return all_outcomes


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    ap = argparse.ArgumentParser(description="Supermarket Compare ETL CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser(
        "run-chain",
        help="Download (unless --skip-download) and ingest Stores + tracked PriceFull/PromoFull for one chain",
    )
    p_run.add_argument("--chain", default="RAMI_LEVY", choices=sorted(CHAINS_REGISTRY))
    p_run.add_argument("--skip-download", action="store_true")

    p_stores = sub.add_parser(
        "sync-stores",
        help="Weekly Stores XML download + ingestion + store_coordinates.csv sync across v1 chains",
    )
    p_stores.add_argument("--chains", nargs="+", default=list(V1_ACTIVE_CHAINS), choices=sorted(CHAINS_REGISTRY))
    p_stores.add_argument("--skip-download", action="store_true")

    p_daily = sub.add_parser(
        "run-daily",
        help="Daily PriceFull + PromoFull download and ingestion across tracked stores of v1 chains",
    )
    p_daily.add_argument("--chains", nargs="+", default=list(V1_ACTIVE_CHAINS), choices=sorted(CHAINS_REGISTRY))
    p_daily.add_argument("--skip-download", action="store_true")
    p_daily.add_argument("--with-stores", action="store_true", help="Also refresh Stores XML before daily run")

    p_img = sub.add_parser(
        "cache-images",
        help="Download and cache product packshots onto local disk (<raw_dir>/_images/)",
    )
    p_img.add_argument("--min-chains", type=int, default=3, choices=[1, 2, 3])
    p_img.add_argument("--limit", type=int, default=None)

    p_is = sub.add_parser("inspect-item-status", help="Inspect <ItemStatus> value counts across samples/")
    p_is.add_argument("--samples-dir", default="samples")

    args = ap.parse_args(argv)
    if args.cmd == "cache-images":
        stats = run_cache_images(min_chains=args.min_chains, limit=args.limit)
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "run-chain":
        outcomes = run_chain_pipeline(args.chain, skip_download=args.skip_download)
        print(json.dumps(outcomes, ensure_ascii=False, indent=2, default=str))
        failed = [o for o in outcomes if o["status"] == "FAILED"]
        return 1 if failed else 0

    if args.cmd == "sync-stores":
        outcomes = run_sync_stores(tuple(args.chains), skip_download=args.skip_download)
        print(json.dumps(outcomes, ensure_ascii=False, indent=2, default=str))
        failed = [o for o in outcomes if o["status"] == "FAILED"]
        return 1 if failed else 0

    if args.cmd == "run-daily":
        outcomes = run_daily_pipeline(
            tuple(args.chains),
            skip_download=args.skip_download,
            with_stores=args.with_stores,
        )
        summary = {
            "total_files": len(outcomes),
            "by_status": dict(collections.Counter(str(o["status"]) for o in outcomes)),
            "outcomes": outcomes,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
        if not outcomes:
            return 1
        ok_cnt = sum(1 for o in outcomes if o["status"] in ("SUCCESS", "SKIPPED_DUPLICATE"))
        return 0 if (ok_cnt / len(outcomes)) >= 0.95 else 1

    if args.cmd == "inspect-item-status":
        rep = inspect_item_status(Path(args.samples_dir))
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
