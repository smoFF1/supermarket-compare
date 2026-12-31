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
    IngestionOutcome,
    ensure_active_v1_chains,
    ensure_chain,
    ingest_price_full_file,
    ingest_promo_full_file,
    ingest_stores_file,
    load_store_coordinates_csv,
    recompute_all_product_sizes,
    seed_categories_from_csv,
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
                root = etree.fromstring(
                    txt.encode("utf-8"),
                    etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False, no_network=True),
                )
                for it in root.findall(".//Item"):
                    val = (it.findtext("ItemStatus") or "").strip()
                    counts[val if val else "(empty)"] += 1
            report[chain_key][f"{kind} ({len(files)} files)"] = dict(counts)
    return report


def _match_files_to_tracked_pairs(
    candidate_paths: list[Path],
    pattern: re.Pattern[str],
    expected_chain_id: str,
    tracked_pairs: set[tuple[str, str]],
) -> dict[tuple[str, str], Path]:
    """Map each tracked `(sub_chain_id, store_code)` to its newest matching file."""
    min_dt = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
    best_by_pair: dict[tuple[str, str], Path] = {}
    for p in sorted(candidate_paths):
        if not p.is_file():
            continue
        m = pattern.match(p.name)
        if not m or m["chain"] != expected_chain_id:
            continue
        sub_id = normalize_store_code(m["sub"])
        sc = normalize_store_code(m["store"])
        prev = best_by_pair.get((sub_id, sc))
        if prev is None or (parse_filename_published_at(p.name) or min_dt, p.name) >= (
            parse_filename_published_at(prev.name) or min_dt,
            prev.name,
        ):
            best_by_pair[(sub_id, sc)] = p

    by_sc: dict[str, list[Path]] = collections.defaultdict(list)
    for (_, sc), path in best_by_pair.items():
        by_sc[sc].append(path)

    tracked_sc_counts = collections.Counter(sc for _, sc in tracked_pairs)
    resolved: dict[tuple[str, str], Path] = {}
    for sub_id, sc in tracked_pairs:
        exact = best_by_pair.get((sub_id, sc))
        if exact is not None:
            resolved[(sub_id, sc)] = exact
        elif tracked_sc_counts[sc] == 1 and len(by_sc.get(sc, [])) == 1:
            resolved[(sub_id, sc)] = by_sc[sc][0]
    return resolved


def evaluate_pipeline_health(outcomes: list[dict[str, object]], required_chains: tuple[str, ...] = ()) -> tuple[bool, float]:
    """Return `(is_healthy, ok_ratio)` over all expected file outcomes."""
    if not outcomes:
        return False, 0.0
    ok_cnt = sum(1 for o in outcomes if o.get("status") in ("SUCCESS", "SKIPPED_DUPLICATE"))
    ratio = ok_cnt / len(outcomes)
    if ratio < 0.95:
        return False, ratio

    for sk in required_chains:
        cid = str(CHAINS_REGISTRY[sk]["chain_id"])
        chain_outs = [o for o in outcomes if o.get("chain_id") == cid]
        if not chain_outs:
            return False, ratio
        if not any(o.get("status") in ("SUCCESS", "SKIPPED_DUPLICATE") for o in chain_outs):
            return False, ratio
    return True, ratio


def run_sync_stores(
    chains: tuple[str, ...] = V1_ACTIVE_CHAINS,
    skip_download: bool = False,
) -> list[dict[str, object]]:
    """Weekly Stores sync across target chains + coordinate sync."""
    settings = get_settings()
    coords_csv = settings.data_dir / "store_coordinates.csv"
    cbs_csv = settings.data_dir / "cbs_localities.csv"
    load_store_coordinates_csv(coords_csv)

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
        stores_path: Path | None = None

        if not skip_download:
            try:
                dl_files = downloader.download_stores(scraper_key)
                if dl_files:
                    stores_path = dl_files[-1].path
            except Exception as exc:  # noqa: BLE001
                results.append(
                    IngestionOutcome(
                        chain_id=chain_id,
                        file_name=f"{scraper_key}:Stores",
                        file_type="Stores",
                        status="FAILED",
                        error_summary=f"DownloadError ({type(exc).__name__}): {exc}",
                    ).__dict__
                )
                continue
        else:
            chain_raw_dir = settings.raw_dir / scraper_key
            stores_files = sorted(
                (p for p in chain_raw_dir.glob("Stores*") if p.is_file()) if chain_raw_dir.is_dir() else [],
                key=lambda p: (parse_filename_published_at(p.name) or min_dt, p.name),
            )
            if stores_files:
                stores_path = stores_files[-1]

        if stores_path is None:
            results.append(
                IngestionOutcome(
                    chain_id=chain_id,
                    file_name=f"{scraper_key}:Stores",
                    file_type="Stores",
                    status="MISSING_REMOTE_FILE",
                    error_summary="No Stores XML file found",
                ).__dict__
            )
            continue

        with get_psycopg_conn() as conn:
            out = ingest_stores_file(
                conn,
                stores_path,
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
    tracked_pairs = {(sub_id, sc) for (cid, sub_id, sc) in coords if cid == chain_id}
    sorted_pairs = sorted(
        tracked_pairs,
        key=lambda x: (int(x[0]) if x[0].isdigit() else 0, int(x[1]) if x[1].isdigit() else 0),
    )

    with get_psycopg_conn() as conn:
        ensure_chain(conn, scraper_key)
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM stores WHERE chain_id = %s;", (chain_id,))
            existing_stores_cnt = int(cur.fetchone()[0])

    need_stores = include_stores or existing_stores_cnt == 0
    downloader = IlSupermarketDownloader(raw_dir=settings.raw_dir)
    results: list[dict[str, object]] = []

    downloaded_stores: list[Path] = []
    downloaded_daily: list[Path] = []

    if not skip_download:
        try:
            if need_stores:
                downloaded_stores = [d.path for d in downloader.download_stores(scraper_key)]
            if include_promos:
                downloaded_daily = [d.path for d in downloader.download_daily_for_stores(scraper_key, tracked_pairs)]
            else:
                downloaded_daily = [
                    d.path for d in downloader.download_latest_price_full_for_stores(scraper_key, tracked_pairs)
                ]
        except Exception as exc:  # noqa: BLE001
            err_msg = f"DownloadError ({type(exc).__name__}): {exc}"
            if need_stores:
                results.append(
                    IngestionOutcome(chain_id, f"{scraper_key}:Stores", "Stores", "FAILED", error_summary=err_msg).__dict__
                )
            for sub_id, sc in sorted_pairs:
                results.append(
                    IngestionOutcome(
                        chain_id, f"{scraper_key}:PriceFull:{sub_id}-{sc}", "PriceFull", "FAILED", error_summary=err_msg
                    ).__dict__
                )
                if include_promos:
                    results.append(
                        IngestionOutcome(
                            chain_id, f"{scraper_key}:PromoFull:{sub_id}-{sc}", "PromoFull", "FAILED", error_summary=err_msg
                        ).__dict__
                    )
            return results

    chain_raw_dir = settings.raw_dir / scraper_key
    min_dt = dt.datetime.min.replace(tzinfo=dt.timezone.utc)

    with get_psycopg_conn() as conn:
        if need_stores:
            if not skip_download:
                stores_candidates = downloaded_stores
            else:
                stores_candidates = (
                    sorted(
                        (p for p in chain_raw_dir.glob("Stores*") if p.is_file()),
                        key=lambda p: (parse_filename_published_at(p.name) or min_dt, p.name),
                    )
                    if chain_raw_dir.is_dir()
                    else []
                )
            if stores_candidates:
                out = ingest_stores_file(
                    conn, stores_candidates[-1], chain_id, cbs_csv=cbs_csv, coordinates_csv=coords_csv
                )
                results.append(out.__dict__)
            else:
                results.append(
                    IngestionOutcome(
                        chain_id, f"{scraper_key}:Stores", "Stores", "MISSING_REMOTE_FILE", error_summary="No Stores file"
                    ).__dict__
                )

        sync_store_coordinates(conn, coords_csv)

        candidate_files = (
            downloaded_daily
            if not skip_download
            else (sorted(p for p in chain_raw_dir.iterdir() if p.is_file()) if chain_raw_dir.is_dir() else [])
        )

        pf_by_pair = _match_files_to_tracked_pairs(
            candidate_files, PRICE_FULL_NAME_RE, chain_id, tracked_pairs
        )
        for pair in sorted_pairs:
            p_path = pf_by_pair.get(pair)
            if p_path is None:
                results.append(
                    IngestionOutcome(
                        chain_id=chain_id,
                        file_name=f"{scraper_key}:PriceFull:{pair[0]}-{pair[1]}",
                        file_type="PriceFull",
                        status="MISSING_REMOTE_FILE",
                        error_summary="Store did not publish a PriceFull file on portal",
                    ).__dict__
                )
            else:
                results.append(ingest_price_full_file(conn, p_path, chain_id).__dict__)

        if include_promos:
            pr_by_pair = _match_files_to_tracked_pairs(
                candidate_files, PROMO_FULL_NAME_RE, chain_id, tracked_pairs
            )
            for pair in sorted_pairs:
                pr_path = pr_by_pair.get(pair)
                if pr_path is None:
                    results.append(
                        IngestionOutcome(
                            chain_id=chain_id,
                            file_name=f"{scraper_key}:PromoFull:{pair[0]}-{pair[1]}",
                            file_type="PromoFull",
                            status="MISSING_REMOTE_FILE",
                            error_summary="Store did not publish a PromoFull file on portal",
                        ).__dict__
                    )
                else:
                    results.append(ingest_promo_full_file(conn, pr_path, chain_id).__dict__)

    return results


def _load_barcodes_file(barcodes_file: Path, limit: int | None = None) -> list[str]:
    if not barcodes_file.is_file():
        raise FileNotFoundError(f"Barcodes file not found: {barcodes_file}")
    out: list[str] = []
    seen: set[str] = set()
    for raw_line in barcodes_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        token = line.split(",")[0].strip().strip('"').strip("'")
        if token.lower() == "barcode":
            continue
        if token.isdigit() and len(token) in (8, 13) and token not in seen:
            seen.add(token)
            out.append(token)
            if limit is not None and limit > 0 and len(out) >= limit:
                break
    return out


def run_cache_images(
    min_chains: int = 3,
    limit: int | None = None,
    barcodes_file: Path | None = None,
) -> dict[str, int | bool | None]:
    """Manual one-off tool to cache studio packshots locally when IMAGE_FETCH_ENABLED=true."""
    settings = get_settings()
    if not settings.image_fetch_enabled:
        logger.info("IMAGE_FETCH_ENABLED is false; skipping outbound image fetch.")
        return {
            "fetch_enabled": False,
            "total": 0,
            "already_on_disk": 0,
            "downloaded": 0,
            "missing": 0,
            "skipped_robots": 0,
            "transient_errors": 0,
            "stopped_status": None,
        }

    with get_psycopg_conn() as conn:
        if barcodes_file is not None:
            target_bcs = _load_barcodes_file(barcodes_file, limit=limit)
        else:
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
        help="Manual one-off tool (requires IMAGE_FETCH_ENABLED=true) to cache packshots onto local disk",
    )
    p_img.add_argument("--min-chains", type=int, default=3, choices=[1, 2, 3])
    p_img.add_argument("--limit", type=int, default=None)
    p_img.add_argument(
        "--barcodes-file",
        type=str,
        default=None,
        help="Optional file containing barcodes (one per line or CSV with barcode column)",
    )

    p_is = sub.add_parser("inspect-item-status", help="Inspect <ItemStatus> value counts across samples/")
    p_is.add_argument("--samples-dir", default="samples")

    sub.add_parser(
        "recompute-sizes",
        help="Idempotently recompute canonical package sizes across all products and report A4 coverage & size_conflict count",
    )

    p_seed_cat = sub.add_parser(
        "seed-categories",
        help="Idempotently upsert canonical categories from data/categories.csv into PostgreSQL",
    )
    p_seed_cat.add_argument("--csv", default=None, help="Path to categories.csv (defaults to data/categories.csv)")

    sub.add_parser(
        "classify-deterministic",
        help="Run zero-cost high-precision deterministic pre-classifier over PENDING products",
    )

    p_cls = sub.add_parser(
        "classify-products",
        help="Classify PENDING products via configured .env OpenAI-compatible LLM (use --dry-run for quota/token gate)",
    )
    p_cls.add_argument("--dry-run", action="store_true", help="Estimate batches, tokens, and runtime without calling LLM")
    scope_grp = p_cls.add_mutually_exclusive_group()
    scope_grp.add_argument(
        "--active-only",
        dest="active_only",
        action="store_true",
        default=True,
        help="Classify active products in v_current_prices first (default)",
    )
    scope_grp.add_argument(
        "--all",
        dest="active_only",
        action="store_false",
        help="Include inactive/delisted PENDING products as well",
    )
    p_cls.add_argument("--limit", type=int, default=None, help="Optional maximum number of PENDING products to process")
    p_cls.add_argument("--batch-size", type=int, default=None, help="Override batch size (default 50)")
    p_cls.add_argument("--skip-outliers", action="store_true", help="Skip post-classification price outlier pass")

    p_out = sub.add_parser(
        "detect-outliers",
        help="Flag classified products whose barcode median unit price is <0.2x or >5.0x category median as NEEDS_REVIEW",
    )
    p_out.add_argument("--min-category-barcodes", type=int, default=5)
    p_out.add_argument("--low-factor", type=float, default=0.2)
    p_out.add_argument("--high-factor", type=float, default=5.0)

    p_exp = sub.add_parser(
        "export-review",
        help="Export NEEDS_REVIEW products to CSV for manual owner review",
    )
    p_exp.add_argument("--output", default="data/needs_review.csv", help="Destination CSV path")

    p_imp = sub.add_parser(
        "import-review",
        help="Import manual review CSV overrides into products (sets DONE + classification_source=MANUAL and refreshes search_text)",
    )
    p_imp.add_argument("--input", required=True, help="Source CSV path with manual overrides")

    args = ap.parse_args(argv)
    if args.cmd == "run-chain":
        outcomes = run_chain_pipeline(args.chain, skip_download=args.skip_download)
        print(json.dumps(outcomes, ensure_ascii=False, indent=2, default=str))
        healthy, _ = evaluate_pipeline_health(outcomes, required_chains=(args.chain,))
        return 0 if healthy else 1

    if args.cmd == "sync-stores":
        outcomes = run_sync_stores(tuple(args.chains), skip_download=args.skip_download)
        print(json.dumps(outcomes, ensure_ascii=False, indent=2, default=str))
        bad = [o for o in outcomes if o["status"] not in ("SUCCESS", "SKIPPED_DUPLICATE")]
        return 1 if bad else 0

    if args.cmd == "run-daily":
        chains_t = tuple(args.chains)
        outcomes = run_daily_pipeline(
            chains_t,
            skip_download=args.skip_download,
            with_stores=args.with_stores,
        )
        healthy, ratio = evaluate_pipeline_health(outcomes, required_chains=chains_t)
        summary = {
            "expected_files": len(outcomes),
            "clean_ratio": round(ratio, 4),
            "healthy": healthy,
            "by_status": dict(collections.Counter(str(o["status"]) for o in outcomes)),
            "outcomes": outcomes,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
        return 0 if healthy else 1

    if args.cmd == "cache-images":
        if not get_settings().image_fetch_enabled:
            print(
                "IMAGE_FETCH_ENABLED is false; outbound image fetching is disabled (saved 0 files). "
                "Set IMAGE_FETCH_ENABLED=true explicitly for a manual one-off run."
            )
            return 1
        bc_file = Path(args.barcodes_file) if args.barcodes_file else None
        stats = run_cache_images(min_chains=args.min_chains, limit=args.limit, barcodes_file=bc_file)
        print(f"Saved {stats['downloaded']} image files.")
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "inspect-item-status":
        rep = inspect_item_status(Path(args.samples_dir))
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "recompute-sizes":
        with get_psycopg_conn() as conn:
            stats = recompute_all_product_sizes(conn)
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "seed-categories":
        csv_path = Path(args.csv) if args.csv else (get_settings().data_dir / "categories.csv")
        with get_psycopg_conn() as conn:
            cnt = seed_categories_from_csv(conn, csv_path)
        print(json.dumps({"seeded_categories": cnt, "csv": str(csv_path)}, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "classify-deterministic":
        from app.etl.classifier import classify_deterministic_products

        with get_psycopg_conn() as conn:
            det_stats = classify_deterministic_products(conn)
        print(json.dumps(det_stats, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "classify-products":
        from app.etl.classifier import (
            check_llm_credentials,
            classify_pending_products,
            estimate_classification_cost,
        )
        from app.etl.review import detect_price_outliers

        with get_psycopg_conn() as conn:
            if args.dry_run:
                gate = estimate_classification_cost(
                    conn,
                    active_only=args.active_only,
                    limit=args.limit,
                )
                print(json.dumps(gate, ensure_ascii=False, indent=2))
                return 0

            creds_ok, missing = check_llm_credentials()
            if not creds_ok:
                gate = estimate_classification_cost(
                    conn,
                    active_only=args.active_only,
                    limit=args.limit,
                )
                print(
                    f"ERROR: Missing LLM configuration in .env ({', '.join(missing)}). "
                    "Set LLM_BASE_URL, LLM_MODEL, and LLM_API_KEY before running live classification."
                )
                print(json.dumps(gate, ensure_ascii=False, indent=2))
                return 1

            cls_stats = classify_pending_products(
                conn,
                active_only=args.active_only,
                limit=args.limit,
                batch_size=args.batch_size,
                run_deterministic_first=True,
            )
            out_stats = detect_price_outliers(conn) if not args.skip_outliers else None
        print(json.dumps({"classification": cls_stats, "outliers": out_stats}, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "detect-outliers":
        from app.etl.review import detect_price_outliers

        with get_psycopg_conn() as conn:
            out_stats = detect_price_outliers(
                conn,
                min_category_barcodes=args.min_category_barcodes,
                low_factor=args.low_factor,
                high_factor=args.high_factor,
            )
        print(json.dumps(out_stats, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "export-review":
        from app.etl.review import export_needs_review_csv

        out_path = Path(args.output)
        with get_psycopg_conn() as conn:
            cnt = export_needs_review_csv(conn, out_path)
        print(json.dumps({"exported_rows": cnt, "output": str(out_path)}, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "import-review":
        from app.etl.review import import_manual_review_csv

        in_path = Path(args.input)
        with get_psycopg_conn() as conn:
            res = import_manual_review_csv(conn, in_path)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
