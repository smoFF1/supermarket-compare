"""Scheduled ETL & M3 classification worker (SPEC v2.3 Sections 3, 5.4 & M2/M3):
- Weekly Stores XML sync (Sunday 04:00 Asia/Jerusalem).
- Daily PriceFull + PromoFull sync for tracked stores (Daily 15:00 Asia/Jerusalem).
- Optional background M3 classification + statistical outlier pass for PENDING products
  (strictly configured via .env; gated behind LLM_AUTO_CLASSIFY_IN_WORKER=true).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
from typing import Any

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import get_settings
from app.db import get_psycopg_conn
from app.etl.classifier import (
    LLMProviderCallable,
    check_llm_credentials,
    classify_deterministic_products,
    classify_pending_products,
    estimate_classification_cost,
)
from app.etl.cli import (
    evaluate_pipeline_health,
    run_cache_images,
    run_daily_pipeline,
    run_sync_stores,
)
from app.etl.normalize import ISRAEL_TZ, V1_ACTIVE_CHAINS
from app.etl.review import detect_price_outliers

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("supermarket.worker")


def job_weekly_stores() -> None:
    logger.info("Running scheduled weekly Stores sync...")
    outcomes = run_sync_stores(V1_ACTIVE_CHAINS)
    failed = [o for o in outcomes if o.get("status") not in ("SUCCESS", "SKIPPED_DUPLICATE")]
    if failed:
        logger.error("Weekly Stores sync DEGRADED/FAILED (%d/%d failed): %s", len(failed), len(outcomes), failed)
    else:
        logger.info("Weekly Stores sync succeeded (%d/%d)", len(outcomes), len(outcomes))


def job_daily_prices_and_promos() -> None:
    logger.info("Running scheduled daily PriceFull + PromoFull sync...")
    outcomes = run_daily_pipeline(V1_ACTIVE_CHAINS)
    healthy, ratio = evaluate_pipeline_health(outcomes, required_chains=V1_ACTIVE_CHAINS)
    ok = sum(1 for o in outcomes if o.get("status") in ("SUCCESS", "SKIPPED_DUPLICATE"))
    if not healthy:
        bad = [o for o in outcomes if o.get("status") not in ("SUCCESS", "SKIPPED_DUPLICATE")]
        logger.error(
            "Daily sync BELOW HEALTH THRESHOLD: %d/%d (%.1f%% < 95%% or chain failure). Sample issues: %s",
            ok,
            len(outcomes),
            ratio * 100.0,
            bad[:10],
        )
    else:
        logger.info("Daily sync healthy: %d/%d (%.1f%%)", ok, len(outcomes), ratio * 100.0)

    if get_settings().image_fetch_enabled:
        try:
            img_stats = run_cache_images(min_chains=3, limit=300)
            logger.info("Daily new core product image cache finished: %s", img_stats)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Daily image cache step encountered an error: %s", exc)

    settings = get_settings()
    if settings.llm_auto_classify_in_worker:
        creds_ok, missing = check_llm_credentials(settings)
        if not creds_ok:
            logger.warning(
                "LLM_AUTO_CLASSIFY_IN_WORKER is true, but .env is missing %s; running deterministic layer only.",
                missing,
            )
            try:
                with get_psycopg_conn() as conn:
                    det_out = classify_deterministic_products(conn, settings)
                logger.info("Daily deterministic classification finished: %s", det_out)
            except Exception as exc:  # noqa: BLE001
                logger.error("Daily deterministic classification encountered an error: %s", exc, exc_info=True)
        else:
            try:
                cls_out = run_m3_classification_pass(active_only=True, run_outliers=True)
                logger.info("Daily M3 classification & outlier pass finished: %s", cls_out)
            except Exception as exc:  # noqa: BLE001
                logger.error("Daily M3 classification pass encountered an error: %s", exc, exc_info=True)


def run_m3_classification_pass(
    active_only: bool = True,
    limit: int | None = None,
    batch_size: int | None = None,
    run_outliers: bool = True,
    llm_caller: LLMProviderCallable | None = None,
) -> dict[str, Any]:
    """Run deterministic pre-pass + LLM classification pass over PENDING products and optional outlier check."""
    settings = get_settings()
    with get_psycopg_conn() as conn:
        cls_stats = classify_pending_products(
            conn,
            settings=settings,
            llm_caller=llm_caller,
            active_only=active_only,
            limit=limit,
            batch_size=batch_size,
            run_deterministic_first=True,
        )
        outlier_stats = detect_price_outliers(conn) if run_outliers else None
    return {"classification": cls_stats, "outliers": outlier_stats}


def create_scheduler() -> BlockingScheduler:
    scheduler = BlockingScheduler(timezone=ISRAEL_TZ)
    scheduler.add_job(
        job_weekly_stores,
        trigger=CronTrigger(day_of_week="sun", hour=4, minute=0, timezone=ISRAEL_TZ),
        id="weekly_stores_sync",
        name="Weekly Stores XML sync (Sunday 04:00 IL)",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    scheduler.add_job(
        job_daily_prices_and_promos,
        trigger=CronTrigger(hour=15, minute=0, timezone=ISRAEL_TZ),
        id="daily_price_and_promo_sync",
        name="Daily PriceFull & PromoFull sync (15:00 IL)",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    return scheduler


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Supermarket Compare background worker")
    ap.add_argument(
        "--classify-dry-run",
        action="store_true",
        help="Estimate PENDING product batches, tokens, and .env LLM readiness without making API calls",
    )
    ap.add_argument(
        "--classify-once",
        action="store_true",
        help="Run a one-shot deterministic + LLM classification + outlier detection pass and exit",
    )
    ap.add_argument("--all", dest="active_only", action="store_false", default=True, help="Include inactive barcodes")
    ap.add_argument("--limit", type=int, default=None, help="Optional cap on products for --classify-once/--classify-dry-run")
    args = ap.parse_args(argv)

    if args.classify_dry_run:
        with get_psycopg_conn() as conn:
            report = estimate_classification_cost(conn, active_only=args.active_only, limit=args.limit)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.classify_once:
        creds_ok, missing = check_llm_credentials()
        if not creds_ok:
            logger.error("Cannot run --classify-once; missing .env settings: %s", ", ".join(missing))
            return 1
        out = run_m3_classification_pass(active_only=args.active_only, limit=args.limit, run_outliers=True)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if os.environ.get("WORKER_RUN_ON_STARTUP", "").lower() in ("1", "true", "yes"):
        job_daily_prices_and_promos()

    scheduler = create_scheduler()

    def _shutdown(signum: int, _frame: object) -> None:
        logger.info("Received signal %d, shutting down worker scheduler...", signum)
        scheduler.shutdown(wait=False)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    for job in scheduler.get_jobs():
        logger.info("Scheduled job registered: %s (%s)", job.id, job.trigger)

    logger.info("ETL worker scheduler started (timezone=Asia/Jerusalem).")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
