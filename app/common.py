from __future__ import annotations

import datetime as dt

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.etl.normalize import ISRAEL_TZ, is_suspect_price_mismatch


def find_mismatch_suspect_barcodes(db: Session, suspect_barcodes: list[str]) -> set[str]:
    """Among barcodes already flagged `price_ratio_suspect=True` (ratio > 2.5), return the subset
    that also look like a barcode/pack mismatch (`^729000000\\d{4}$`, `^977`, or token Jaccard < 0.35)."""
    if not suspect_barcodes:
        return set()
    obs_rows = db.execute(
        text(
            """
            SELECT barcode, raw_name
              FROM product_name_observations
             WHERE barcode = ANY(:bcs)
             ORDER BY barcode ASC, chain_id ASC;
            """
        ),
        {"bcs": suspect_barcodes},
    ).mappings()
    names_by_bc: dict[str, list[str]] = {}
    for r in obs_rows:
        names_by_bc.setdefault(str(r["barcode"]), []).append(str(r["raw_name"]))
    return {
        bc
        for bc in suspect_barcodes
        if is_suspect_price_mismatch(bc, names_by_bc.get(bc, []))
    }


def freshness_threshold_hours(now_utc: dt.datetime) -> float:
    """SPEC Section 10: >72h across Shabbat/Sunday recovery & Israeli holidays, >48h on weekdays."""
    now_il = now_utc.astimezone(ISRAEL_TZ)
    if now_il.weekday() in (5, 6):
        return 72.0
    try:
        import holidays

        il_holidays = holidays.country_holidays("IL", years={now_il.year, now_il.year - 1})
        if now_il.date() in il_holidays or (now_il.date() - dt.timedelta(days=1)) in il_holidays:
            return 72.0
    except Exception:  # noqa: BLE001
        pass
    return 48.0


def is_chain_stale(last_ok: dt.datetime | None, now_utc: dt.datetime) -> bool:
    if last_ok is None:
        return True
    threshold_hours = freshness_threshold_hours(now_utc)
    return (now_utc - last_ok).total_seconds() > threshold_hours * 3600.0


# Underscore aliases for backwards compatibility when re-exported by app.api.v1
_find_mismatch_suspect_barcodes = find_mismatch_suspect_barcodes
_freshness_threshold_hours = freshness_threshold_hours
_is_chain_stale = is_chain_stale
