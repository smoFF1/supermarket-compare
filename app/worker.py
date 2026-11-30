"""Scheduled ETL worker (SPEC v2.3 Section 3 & M2):
- Weekly Stores XML sync (Sunday 04:00 Asia/Jerusalem).
- Daily PriceFull + PromoFull sync for tracked stores (Daily 15:00 Asia/Jerusalem).
"""
from __future__ import annotations

import logging
import os
import signal
import sys

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import get_settings
from app.etl.cli import (
    evaluate_pipeline_health,
    run_cache_images,
    run_daily_pipeline,
    run_sync_stores,
)
from app.etl.normalize import ISRAEL_TZ, V1_ACTIVE_CHAINS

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


def main() -> int:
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
