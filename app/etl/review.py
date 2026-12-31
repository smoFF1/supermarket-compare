"""Calibrated statistical price outlier detection and manual review CSV CLI helpers (SPEC v2.3 Section 5.4).

Rules enforced:
- Statistical outlier detection runs over DISTINCT active barcodes in `v_current_prices`:
  1. First compute each barcode's median unit price across active tracked stores
     (`price_per_100` for `g`/`ml` categories where `normalized_unit == default_unit`;
      `price_per_unit` for `unit` categories).
  2. Exclude cross-chain barcode/pack collisions (`price_ratio_suspect` + `is_suspect_price_mismatch`),
     preserving matching-name products (e.g. Listerine) in harmony with M2.1/M2.2.
  3. Skip categories with `< min_category_barcodes` (default 5) distinct priced barcodes and exclude `other`.
  4. Compute the category median across distinct barcodes (avoiding store-count weighting bias).
  5. Flag non-`MANUAL` barcodes whose barcode median is `< low_factor` (default `0.2x`) or `> high_factor`
     (default `5.0x`) of the category median as `classification_status = 'NEEDS_REVIEW'`,
     `review_reason = 'PRICE_OUTLIER'`.
- `export-review` exports `NEEDS_REVIEW` rows to CSV.
- `import-review` applies manual overrides with `classification_source = 'MANUAL'`,
  `classification_status = 'DONE'`, `review_reason = NULL`, and refreshes `search_text`.
"""
from __future__ import annotations

import csv
import json
import statistics
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import psycopg

from app.etl.classifier import load_db_categories_map, sanitize_explicit_attributes
from app.etl.normalize import is_suspect_price_mismatch, normalize_search_text

REVIEW_CSV_COLUMNS = [
    "barcode",
    "display_name",
    "manufacturer",
    "normalized_amount",
    "normalized_unit",
    "pack_count",
    "category_slug",
    "brand",
    "classification_source",
    "confidence_score",
    "review_reason",
    "attributes_json",
]


def detect_price_outliers(
    conn: psycopg.Connection,
    min_category_barcodes: int = 5,
    low_factor: float = 0.2,
    high_factor: float = 5.0,
) -> dict[str, Any]:
    """Flag classified products as `NEEDS_REVIEW` (`review_reason = 'PRICE_OUTLIER'`) when their
    per-barcode median `price_per_100` (`g`/`ml`) or `price_per_unit` (`unit`) across active stores
    is `< low_factor` (`0.2x`) or `> high_factor` (`5.0x`) of the category median across distinct barcodes."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT v.barcode,
                   p.category_slug,
                   cat.default_unit,
                   p.normalized_unit,
                   v.price_per_100,
                   v.price_per_unit,
                   p.price_ratio_suspect,
                   p.classification_source,
                   p.classification_status,
                   p.review_reason
              FROM v_current_prices v
              JOIN products p ON p.barcode = v.barcode
              JOIN categories cat ON cat.slug = p.category_slug
              JOIN stores s ON s.id = v.store_id
              JOIN chains c ON c.chain_id = s.chain_id
             WHERE s.is_tracked = TRUE
               AND c.is_active = TRUE
               AND p.size_conflict = FALSE
               AND p.category_slug IS NOT NULL
               AND p.category_slug <> 'other'
               AND (
                 p.classification_status = 'DONE'
                 OR (p.classification_status = 'NEEDS_REVIEW' AND p.review_reason = 'PRICE_OUTLIER')
               );
            """
        )
        raw_rows = cur.fetchall()

        suspect_bcs = sorted({str(r[0]) for r in raw_rows if r[6]})
        mismatch_bcs: set[str] = set()
        if suspect_bcs:
            cur.execute(
                """
                SELECT barcode, ARRAY_AGG(raw_name ORDER BY chain_id)
                  FROM product_name_observations
                 WHERE barcode = ANY(%s)
                 GROUP BY barcode;
                """,
                (suspect_bcs,),
            )
            for bc, names in cur.fetchall():
                if is_suspect_price_mismatch(str(bc), [str(n) for n in (names or [])]):
                    mismatch_bcs.add(str(bc))

    # Group store-level normalized price metrics by (category_slug, barcode)
    by_cat_bc: dict[str, dict[str, list[float]]] = {}
    manual_bcs: set[str] = set()
    prev_outlier_bcs: set[str] = set()

    for (
        bc,
        cat_slug,
        def_unit,
        norm_unit,
        pp100,
        ppunit,
        _susp,
        cls_source,
        cls_status,
        rev_reason,
    ) in raw_rows:
        bc_s = str(bc)
        if bc_s in mismatch_bcs:
            continue

        metric_val: float | None = None
        if def_unit in ("g", "ml"):
            if norm_unit == def_unit and pp100 is not None and float(pp100) > 0:
                metric_val = float(pp100)
        elif def_unit == "unit":
            if ppunit is not None and float(ppunit) > 0:
                metric_val = float(ppunit)

        if metric_val is None:
            continue

        if str(cls_source) == "MANUAL":
            manual_bcs.add(bc_s)
        if str(cls_status) == "NEEDS_REVIEW" and str(rev_reason or "") == "PRICE_OUTLIER":
            prev_outlier_bcs.add(bc_s)

        by_cat_bc.setdefault(str(cat_slug), {}).setdefault(bc_s, []).append(metric_val)

    categories_evaluated = 0
    categories_skipped_small = 0
    flagged_low: list[str] = []
    flagged_high: list[str] = []
    cleared_previous: list[str] = []

    eff_min_barcodes = max(1, int(min_category_barcodes))

    with conn.cursor() as cur:
        for cat_slug, bc_prices in sorted(by_cat_bc.items()):
            # Exclude MANUAL overrides per Phase B.7; count distinct active priced barcodes
            non_manual_prices = {bc: vals for bc, vals in bc_prices.items() if bc not in manual_bcs}
            if len(non_manual_prices) < eff_min_barcodes:
                categories_skipped_small += 1
                continue

            categories_evaluated += 1
            # Step 1: Each barcode's median across active stores
            barcode_medians = {bc: statistics.median(vals) for bc, vals in non_manual_prices.items()}
            # Step 2: Category median across distinct barcodes (zero store-count weighting bias)
            cat_median = statistics.median(barcode_medians.values())
            if cat_median <= 0:
                continue

            low_cutoff = low_factor * cat_median
            high_cutoff = high_factor * cat_median

            for bc, bc_med in sorted(barcode_medians.items()):
                is_low = bc_med < low_cutoff
                is_high = bc_med > high_cutoff
                if is_low or is_high:
                    if is_low:
                        flagged_low.append(bc)
                    else:
                        flagged_high.append(bc)
                    cur.execute(
                        """
                        UPDATE products
                           SET classification_status = 'NEEDS_REVIEW',
                               review_reason = 'PRICE_OUTLIER',
                               updated_at = NOW()
                         WHERE barcode = %s
                           AND classification_source <> 'MANUAL';
                        """,
                        (bc,),
                    )
                elif bc in prev_outlier_bcs:
                    cleared_previous.append(bc)
                    cur.execute(
                        """
                        UPDATE products
                           SET classification_status = 'DONE',
                               review_reason = NULL,
                               updated_at = NOW()
                         WHERE barcode = %s
                           AND classification_source <> 'MANUAL'
                           AND review_reason = 'PRICE_OUTLIER';
                        """,
                        (bc,),
                    )
    conn.commit()

    return {
        "min_category_barcodes": eff_min_barcodes,
        "low_factor": low_factor,
        "high_factor": high_factor,
        "categories_evaluated": categories_evaluated,
        "categories_skipped_insufficient_barcodes": categories_skipped_small,
        "flagged_low_count": len(flagged_low),
        "flagged_high_count": len(flagged_high),
        "total_flagged": len(flagged_low) + len(flagged_high),
        "cleared_previous_outliers": len(cleared_previous),
        "flagged_barcodes": sorted(set(flagged_low + flagged_high)),
    }


def export_needs_review_csv(conn: psycopg.Connection, output_path: Path) -> int:
    """Export all `classification_status = 'NEEDS_REVIEW'` products to CSV for manual review."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT barcode,
                   display_name,
                   manufacturer,
                   normalized_amount,
                   normalized_unit,
                   pack_count,
                   category_slug,
                   brand,
                   classification_source,
                   confidence_score,
                   review_reason,
                   attributes
              FROM products
             WHERE classification_status = 'NEEDS_REVIEW'
             ORDER BY COALESCE(review_reason, ''), COALESCE(category_slug, ''), barcode ASC;
            """
        )
        rows = cur.fetchall()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=REVIEW_CSV_COLUMNS)
        writer.writeheader()
        for (
            bc,
            dn,
            mfg,
            amt,
            unit,
            pcnt,
            cat_slug,
            brand,
            cls_src,
            conf,
            reason,
            attrs,
        ) in rows:
            fallback_reason = reason or (
                "LOW_CONFIDENCE" if conf is not None and float(conf) < 0.75 else "NEEDS_REVIEW"
            )
            writer.writerow(
                {
                    "barcode": bc,
                    "display_name": dn,
                    "manufacturer": mfg or "",
                    "normalized_amount": str(amt) if amt is not None else "",
                    "normalized_unit": unit or "",
                    "pack_count": str(pcnt if pcnt is not None else 1),
                    "category_slug": cat_slug or "",
                    "brand": brand or "",
                    "classification_source": cls_src or "NONE",
                    "confidence_score": str(conf) if conf is not None else "",
                    "review_reason": fallback_reason,
                    "attributes_json": json.dumps(attrs or {}, ensure_ascii=False),
                }
            )
    return len(rows)


def import_manual_review_csv(conn: psycopg.Connection, input_path: Path) -> dict[str, int]:
    """Apply manual CSV overrides back into `products`, setting `classification_source = 'MANUAL'`,
    `classification_status = 'DONE'`, `review_reason = NULL`, and refreshing `search_text`."""
    if not input_path.is_file():
        raise FileNotFoundError(f"Review CSV not found: {input_path}")

    categories_map = load_db_categories_map(conn)
    updated = 0
    skipped_missing_barcode = 0

    with input_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or "barcode" not in reader.fieldnames:
            raise ValueError(f"Invalid review CSV {input_path}: missing 'barcode' column")
        csv_rows = list(reader)

    with conn.cursor() as cur:
        for idx, row in enumerate(csv_rows, start=2):
            bc = (row.get("barcode") or "").strip()
            if not bc:
                continue

            cur.execute(
                """
                SELECT display_name, manufacturer, brand, category_slug,
                       normalized_amount, normalized_unit, pack_count, attributes
                  FROM products
                 WHERE barcode = %s;
                """,
                (bc,),
            )
            existing = cur.fetchone()
            if existing is None:
                skipped_missing_barcode += 1
                continue

            cur_dn, cur_mfg, cur_brd, cur_cat, cur_amt, cur_unit, cur_pcnt, cur_attrs = existing

            new_dn = (row.get("display_name") or "").strip() or cur_dn
            new_mfg = (row.get("manufacturer") or "").strip() or cur_mfg

            raw_cat = (row.get("category_slug") or "").strip()
            if raw_cat:
                if raw_cat not in categories_map:
                    raise ValueError(f"Unknown category_slug '{raw_cat}' at {input_path}:{idx}")
                new_cat: str | None = raw_cat
            else:
                new_cat = cur_cat

            raw_brand = row.get("brand")
            if raw_brand is not None and raw_brand.strip() != "":
                new_brand: str | None = raw_brand.strip()[:100]
            else:
                new_brand = cur_brd

            raw_amt = (row.get("normalized_amount") or "").strip()
            raw_unit = (row.get("normalized_unit") or "").strip()
            raw_pcnt = (row.get("pack_count") or "").strip()

            size_overridden = False
            if raw_amt != "" or raw_unit != "":
                if raw_unit not in ("g", "ml", "unit"):
                    raise ValueError(f"Invalid normalized_unit '{raw_unit}' at {input_path}:{idx}")
                try:
                    new_amt: Decimal | None = Decimal(raw_amt).quantize(Decimal("0.01"))
                except InvalidOperation as exc:
                    raise ValueError(f"Invalid normalized_amount '{raw_amt}' at {input_path}:{idx}") from exc
                if new_amt <= 0:
                    raise ValueError(f"normalized_amount must be > 0 at {input_path}:{idx}")
                new_unit: str | None = raw_unit
                size_overridden = True
            else:
                new_amt = cur_amt
                new_unit = cur_unit

            if raw_pcnt != "":
                new_pcnt = int(raw_pcnt)
                if new_pcnt < 1:
                    raise ValueError(f"pack_count must be >= 1 at {input_path}:{idx}")
            else:
                new_pcnt = int(cur_pcnt or 1)

            if new_unit == "unit" and new_amt is not None and size_overridden:
                # SPEC Section 5.3: for unit-measured products, normalized_amount == pack_count
                new_pcnt = int(new_amt)
                new_amt = Decimal(new_pcnt).quantize(Decimal("0.01"))

            raw_attrs = (row.get("attributes_json") or "").strip()
            if raw_attrs:
                parsed_attrs = json.loads(raw_attrs)
                if not isinstance(parsed_attrs, dict):
                    raise ValueError(f"attributes_json must be a JSON object at {input_path}:{idx}")
                new_attrs = sanitize_explicit_attributes(parsed_attrs)
            else:
                new_attrs = cur_attrs or {}

            cat_he = categories_map[new_cat][0] if new_cat and new_cat in categories_map else None
            new_search_text = normalize_search_text(new_dn, new_mfg, new_brand, cat_he)

            cur.execute(
                """
                UPDATE products
                   SET display_name = %s,
                       manufacturer = %s,
                       brand = %s,
                       category_slug = %s,
                       normalized_amount = %s,
                       normalized_unit = %s,
                       pack_count = %s,
                       size_conflict = CASE WHEN %s THEN FALSE ELSE size_conflict END,
                       attributes = %s::jsonb,
                       classification_status = 'DONE',
                       classification_source = 'MANUAL',
                       confidence_score = 1.00,
                       review_reason = NULL,
                       search_text = %s,
                       updated_at = NOW()
                 WHERE barcode = %s;
                """,
                (
                    new_dn,
                    new_mfg,
                    new_brand,
                    new_cat,
                    new_amt,
                    new_unit,
                    new_pcnt,
                    size_overridden,
                    json.dumps(new_attrs, ensure_ascii=False),
                    new_search_text,
                    bc,
                ),
            )
            updated += 1
    conn.commit()
    return {"updated": updated, "skipped_missing_barcode": skipped_missing_barcode}
