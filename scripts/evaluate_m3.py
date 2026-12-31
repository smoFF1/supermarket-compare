#!/usr/bin/env python3
"""Generate stratified evaluation template (`data/eval_set_template.csv`) and evaluate Milestone M3
metrics per SPEC v2.3 Sections 10 & 12:

1. Deterministic size extraction *coverage* (reported strictly as informational coverage, NEVER accuracy).
2. Size extraction *accuracy* on parseable labeled eval-set items (target >= 98%).
3. Category classification *accuracy* overall AND broken down separately by `DETERMINISTIC` vs `LLM`
   (target >= 90%).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings
from app.db import get_psycopg_conn

EVAL_CSV_COLUMNS = [
    "barcode",
    "display_name",
    "manufacturer",
    "active_chains",
    "raw_observations_hint",
    "db_size_source",
    "db_amount",
    "db_unit",
    "db_pack_count",
    "db_classification_source",
    "db_category_slug",
    "is_size_parseable",
    "expected_amount",
    "expected_unit",
    "expected_pack_count",
    "expected_category_slug",
    "notes",
]


def generate_stratified_eval_template(
    conn: psycopg.Connection,
    output_path: Path,
    total_size: int = 150,
) -> dict[str, Any]:
    """Sample a deterministic, stratified 100-200 product evaluation CSV template from active DB products."""
    if not (100 <= total_size <= 200):
        raise ValueError("Stratified evaluation template size must be between 100 and 200 products.")

    strata_quotas = [
        # (description, sql_filter, quota)
        ("deterministic_classified_gml", "p.classification_source = 'DETERMINISTIC' AND p.normalized_unit IN ('g', 'ml')", 40),
        ("deterministic_classified_unit", "p.classification_source = 'DETERMINISTIC' AND p.normalized_unit = 'unit'", 10),
        ("pending_or_llm_xml_gml", "p.classification_source <> 'DETERMINISTIC' AND p.size_source = 'XML_FIELDS' AND p.normalized_unit IN ('g', 'ml')", 45),
        ("pending_or_llm_name_regex", "p.classification_source <> 'DETERMINISTIC' AND p.size_source = 'NAME_REGEX'", 30),
        ("pending_or_llm_unit_only", "p.classification_source <> 'DETERMINISTIC' AND p.normalized_unit = 'unit' AND p.size_source = 'XML_FIELDS'", 15),
        ("unparseable_size_none", "p.size_source = 'NONE'", 10),
    ]

    picked: list[tuple[Any, ...]] = []
    seen_bcs: set[str] = set()
    stratum_counts: dict[str, int] = {}

    with conn.cursor() as cur:
        for label, cond, quota in strata_quotas:
            cur.execute(
                f"""
                WITH active_stats AS (
                  SELECT v.barcode,
                         COUNT(DISTINCT s.chain_id) AS active_chains
                    FROM v_current_prices v
                    JOIN stores s ON s.id = v.store_id
                    JOIN chains c ON c.chain_id = s.chain_id
                   WHERE s.is_tracked = TRUE AND c.is_active = TRUE
                   GROUP BY v.barcode
                )
                SELECT p.barcode,
                       p.display_name,
                       p.manufacturer,
                       a.active_chains,
                       p.size_source,
                       p.normalized_amount,
                       p.normalized_unit,
                       p.pack_count,
                       p.classification_source,
                       p.category_slug
                  FROM products p
                  JOIN active_stats a ON a.barcode = p.barcode
                 WHERE p.size_conflict = FALSE
                   AND ({cond})
                 ORDER BY a.active_chains DESC, md5(p.barcode || 'm3_eval_v1') ASC
                 LIMIT %s;
                """,
                (quota * 2,),
            )
            added = 0
            for row in cur.fetchall():
                bc = str(row[0])
                if bc in seen_bcs:
                    continue
                seen_bcs.add(bc)
                picked.append(row)
                added += 1
                if added >= quota or len(picked) >= total_size:
                    break
            stratum_counts[label] = added

        # Top up to `total_size` from remaining active products if any stratum had fewer items than its quota
        if len(picked) < total_size:
            needed = total_size - len(picked)
            cur.execute(
                """
                WITH active_stats AS (
                  SELECT v.barcode,
                         COUNT(DISTINCT s.chain_id) AS active_chains
                    FROM v_current_prices v
                    JOIN stores s ON s.id = v.store_id
                    JOIN chains c ON c.chain_id = s.chain_id
                   WHERE s.is_tracked = TRUE AND c.is_active = TRUE
                   GROUP BY v.barcode
                )
                SELECT p.barcode,
                       p.display_name,
                       p.manufacturer,
                       a.active_chains,
                       p.size_source,
                       p.normalized_amount,
                       p.normalized_unit,
                       p.pack_count,
                       p.classification_source,
                       p.category_slug
                  FROM products p
                  JOIN active_stats a ON a.barcode = p.barcode
                 WHERE p.size_conflict = FALSE
                 ORDER BY a.active_chains DESC, md5(p.barcode || 'm3_eval_fill') ASC
                 LIMIT %s;
                """,
                (total_size * 2,),
            )
            for row in cur.fetchall():
                bc = str(row[0])
                if bc in seen_bcs:
                    continue
                seen_bcs.add(bc)
                picked.append(row)
                needed -= 1
                if needed <= 0:
                    break

        obs_hints: dict[str, str] = {}
        if seen_bcs:
            cur.execute(
                """
                SELECT barcode,
                       STRING_AGG(
                         raw_name || ' [qty=' || COALESCE(quantity::text, '') || ', uq=' || COALESCE(unit_qty, '') || ', uom=' || COALESCE(unit_of_measure, '') || ']',
                         ' | ' ORDER BY chain_id
                       )
                  FROM product_name_observations
                 WHERE barcode = ANY(%s)
                 GROUP BY barcode;
                """,
                (list(seen_bcs),),
            )
            obs_hints = {str(bc): str(hint) for bc, hint in cur.fetchall()}

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=EVAL_CSV_COLUMNS)
        writer.writeheader()
        for (
            bc,
            dn,
            mfg,
            act_chains,
            sz_src,
            amt,
            unit,
            pcnt,
            cls_src,
            cat_slug,
        ) in picked[:total_size]:
            bc_s = str(bc)
            writer.writerow(
                {
                    "barcode": bc_s,
                    "display_name": dn,
                    "manufacturer": mfg or "",
                    "active_chains": int(act_chains or 0),
                    "raw_observations_hint": obs_hints.get(bc_s, ""),
                    "db_size_source": sz_src,
                    "db_amount": str(amt) if amt is not None else "",
                    "db_unit": unit or "",
                    "db_pack_count": int(pcnt or 1),
                    "db_classification_source": cls_src,
                    "db_category_slug": cat_slug or "",
                    "is_size_parseable": "",
                    "expected_amount": "",
                    "expected_unit": "",
                    "expected_pack_count": "",
                    "expected_category_slug": "",
                    "notes": "",
                }
            )

    return {
        "output": str(output_path),
        "rows_written": min(len(picked), total_size),
        "strata": stratum_counts,
    }


def evaluate_against_db(conn: psycopg.Connection, eval_csv_path: Path) -> dict[str, Any]:
    """Compute SPEC Section 10 metrics:
    1. Deterministic size extraction coverage (informational, separate from accuracy).
    2. Size extraction accuracy on parseable eval-set items (target >= 98%).
    3. Category classification accuracy overall AND broken down by DETERMINISTIC vs LLM (target >= 90%).
    """
    if not eval_csv_path.is_file():
        raise FileNotFoundError(f"Evaluation CSV not found: {eval_csv_path}")

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE normalized_amount IS NOT NULL AND normalized_unit IN ('g', 'ml', 'unit')) AS det_any,
                   COUNT(*) FILTER (WHERE normalized_amount IS NOT NULL AND normalized_unit IN ('g', 'ml')) AS det_gml,
                   COUNT(*) FILTER (WHERE normalized_amount IS NOT NULL AND normalized_unit = 'unit') AS det_unit,
                   COUNT(*) FILTER (WHERE size_source = 'XML_FIELDS') AS src_xml,
                   COUNT(*) FILTER (WHERE size_source = 'NAME_REGEX') AS src_regex,
                   COUNT(*) FILTER (WHERE size_source = 'NONE') AS src_none,
                   COUNT(*) FILTER (WHERE size_conflict = TRUE) AS conflicts,
                   COUNT(*) FILTER (WHERE classification_status = 'DONE') AS cls_done,
                   COUNT(*) FILTER (WHERE classification_status = 'NEEDS_REVIEW') AS cls_review,
                   COUNT(*) FILTER (WHERE classification_status = 'PENDING') AS cls_pending,
                   COUNT(*) FILTER (WHERE classification_status = 'FAILED') AS cls_failed,
                   COUNT(*) FILTER (WHERE classification_source = 'DETERMINISTIC') AS csrc_det,
                   COUNT(*) FILTER (WHERE classification_source = 'LLM') AS csrc_llm,
                   COUNT(*) FILTER (WHERE classification_source = 'MANUAL') AS csrc_manual
              FROM products;
            """
        )
        (
            tot_p,
            det_any,
            det_gml,
            det_unit,
            src_xml,
            src_regex,
            src_none,
            conflicts,
            cls_done,
            cls_review,
            cls_pending,
            cls_failed,
            csrc_det,
            csrc_llm,
            csrc_manual,
        ) = cur.fetchone()

    tot = int(tot_p or 0)
    coverage_report = {
        "note": "Deterministic coverage is an informational metric, NOT accuracy (SPEC Section 10).",
        "total_products": tot,
        "deterministic_any_unit_count": int(det_any or 0),
        "deterministic_any_unit_pct": round(100.0 * int(det_any or 0) / tot, 2) if tot else 0.0,
        "deterministic_weight_volume_gml_count": int(det_gml or 0),
        "deterministic_weight_volume_gml_pct": round(100.0 * int(det_gml or 0) / tot, 2) if tot else 0.0,
        "deterministic_unit_only_count": int(det_unit or 0),
        "unresolved_none_count": int(src_none or 0),
        "by_size_source": {
            "XML_FIELDS": int(src_xml or 0),
            "NAME_REGEX": int(src_regex or 0),
            "NONE": int(src_none or 0),
        },
        "size_conflict_count": int(conflicts or 0),
        "classification_status_counts": {
            "DONE": int(cls_done or 0),
            "NEEDS_REVIEW": int(cls_review or 0),
            "PENDING": int(cls_pending or 0),
            "FAILED": int(cls_failed or 0),
        },
        "classification_source_counts": {
            "DETERMINISTIC": int(csrc_det or 0),
            "LLM": int(csrc_llm or 0),
            "MANUAL": int(csrc_manual or 0),
        },
    }

    with eval_csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        eval_rows = list(csv.DictReader(fh))

    barcodes = [r["barcode"].strip() for r in eval_rows if (r.get("barcode") or "").strip()]
    db_by_bc: dict[str, dict[str, Any]] = {}
    if barcodes:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT barcode, display_name, normalized_amount, normalized_unit,
                       pack_count, size_source, size_conflict,
                       category_slug, classification_status, classification_source, confidence_score
                  FROM products
                 WHERE barcode = ANY(%s);
                """,
                (barcodes,),
            )
            for bc, dn, amt, unit, pcnt, ssrc, sconf, cat_slug, cstat, csrc, conf in cur.fetchall():
                db_by_bc[str(bc)] = {
                    "display_name": dn,
                    "normalized_amount": Decimal(str(amt)).quantize(Decimal("0.01")) if amt is not None else None,
                    "normalized_unit": unit,
                    "pack_count": int(pcnt or 1),
                    "size_source": ssrc,
                    "size_conflict": bool(sconf),
                    "category_slug": cat_slug,
                    "classification_status": cstat,
                    "classification_source": csrc,
                    "confidence_score": float(conf) if conf is not None else None,
                }

    parseable_total = 0
    parseable_correct = 0
    unparseable_total = 0
    unparseable_correct = 0
    size_mismatches: list[dict[str, Any]] = []

    cat_labeled_total = 0
    cat_classified_evaluated = 0
    cat_pending_count = 0
    cat_correct = 0
    by_source_totals: dict[str, list[int]] = {
        "DETERMINISTIC": [0, 0],  # [evaluated, correct]
        "LLM": [0, 0],
        "MANUAL": [0, 0],
    }
    cat_mismatches: list[dict[str, Any]] = []
    missing_in_db: list[str] = []

    for row in eval_rows:
        bc = (row.get("barcode") or "").strip()
        if not bc:
            continue
        db_item = db_by_bc.get(bc)
        if db_item is None:
            missing_in_db.append(bc)
            continue

        raw_parseable = (row.get("is_size_parseable") or "").strip().lower()
        if raw_parseable in ("1", "true", "yes", "0", "false", "no"):
            is_parseable = raw_parseable in ("1", "true", "yes")
            exp_amt_s = (row.get("expected_amount") or "").strip()
            exp_unit = (row.get("expected_unit") or "").strip() or None
            exp_pcnt_s = (row.get("expected_pack_count") or "").strip()
            exp_amt = Decimal(exp_amt_s).quantize(Decimal("0.01")) if exp_amt_s else None
            exp_pcnt = int(exp_pcnt_s) if exp_pcnt_s else 1

            if is_parseable:
                parseable_total += 1
                amt_ok = (
                    db_item["normalized_amount"] is not None
                    and exp_amt is not None
                    and abs(db_item["normalized_amount"] - exp_amt) <= exp_amt * Decimal("0.02")
                )
                unit_ok = db_item["normalized_unit"] == exp_unit
                pack_ok = db_item["pack_count"] == exp_pcnt
                if amt_ok and unit_ok and pack_ok:
                    parseable_correct += 1
                else:
                    size_mismatches.append(
                        {
                            "barcode": bc,
                            "display_name": db_item["display_name"],
                            "expected": {"amount": str(exp_amt), "unit": exp_unit, "pack_count": exp_pcnt},
                            "actual": {
                                "amount": str(db_item["normalized_amount"]) if db_item["normalized_amount"] is not None else None,
                                "unit": db_item["normalized_unit"],
                                "pack_count": db_item["pack_count"],
                                "size_source": db_item["size_source"],
                            },
                        }
                    )
            else:
                unparseable_total += 1
                if db_item["normalized_amount"] is None and db_item["size_source"] == "NONE":
                    unparseable_correct += 1
                else:
                    size_mismatches.append(
                        {
                            "barcode": bc,
                            "display_name": db_item["display_name"],
                            "expected": {"amount": None, "unit": None, "is_size_parseable": False},
                            "actual": {
                                "amount": str(db_item["normalized_amount"]),
                                "unit": db_item["normalized_unit"],
                                "size_source": db_item["size_source"],
                            },
                        }
                    )

        exp_cat = (row.get("expected_category_slug") or "").strip()
        if exp_cat:
            cat_labeled_total += 1
            if db_item["category_slug"] is None and db_item["classification_status"] == "PENDING":
                cat_pending_count += 1
            else:
                cat_classified_evaluated += 1
                src_key = str(db_item["classification_source"] or "NONE")
                is_hit = db_item["category_slug"] == exp_cat
                if src_key in by_source_totals:
                    by_source_totals[src_key][0] += 1
                    if is_hit:
                        by_source_totals[src_key][1] += 1
                if is_hit:
                    cat_correct += 1
                else:
                    cat_mismatches.append(
                        {
                            "barcode": bc,
                            "display_name": db_item["display_name"],
                            "expected_category_slug": exp_cat,
                            "actual_category_slug": db_item["category_slug"],
                            "classification_source": src_key,
                            "classification_status": db_item["classification_status"],
                        }
                    )

    size_acc = round(100.0 * parseable_correct / parseable_total, 2) if parseable_total > 0 else None
    cat_acc = (
        round(100.0 * cat_correct / cat_classified_evaluated, 2)
        if cat_classified_evaluated > 0
        else None
    )

    by_source_report: dict[str, dict[str, Any]] = {}
    for src_name, (ev_cnt, ok_cnt) in by_source_totals.items():
        acc_val = round(100.0 * ok_cnt / ev_cnt, 2) if ev_cnt > 0 else None
        by_source_report[src_name] = {
            "evaluated": ev_cnt,
            "correct": ok_cnt,
            "accuracy_pct": acc_val,
        }

    return {
        "eval_csv": str(eval_csv_path),
        "eval_rows_total": len(eval_rows),
        "eval_rows_matched_in_db": len(eval_rows) - len(missing_in_db),
        "missing_barcodes_in_db": missing_in_db,
        "db_deterministic_size_coverage_a4": coverage_report,
        "eval_size_accuracy": {
            "target_pct": 98.0,
            "parseable_items_evaluated": parseable_total,
            "parseable_items_correct": parseable_correct,
            "size_accuracy_pct": size_acc,
            "meets_target": (size_acc >= 98.0) if size_acc is not None else None,
            "unparseable_items_evaluated": unparseable_total,
            "unparseable_items_correctly_none": unparseable_correct,
            "mismatches": size_mismatches,
        },
        "eval_category_accuracy": {
            "target_pct": 90.0,
            "labeled_items_total": cat_labeled_total,
            "classified_items_evaluated": cat_classified_evaluated,
            "pending_unclassified_items": cat_pending_count,
            "classified_items_correct": cat_correct,
            "overall_accuracy_pct": cat_acc,
            "meets_target": (cat_acc >= 90.0) if cat_acc is not None else None,
            "by_classification_source": by_source_report,
            "mismatches": cat_mismatches,
        },
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate M3 evaluation template or run SPEC Section 10 evaluation metrics")
    ap.add_argument(
        "--generate-template",
        action="store_true",
        help="Generate stratified 100-200 active-product evaluation CSV template at --template-out",
    )
    ap.add_argument(
        "--template-out",
        default=str(get_settings().data_dir / "eval_set_template.csv"),
        help="Destination path for stratified evaluation template CSV",
    )
    ap.add_argument("--sample-size", type=int, default=150, help="Stratified sample size (100-200)")
    ap.add_argument(
        "--eval-csv",
        default=str(get_settings().data_dir / "eval_set.csv"),
        help="Path to manually labeled evaluation CSV",
    )
    args = ap.parse_args(argv)

    with get_psycopg_conn() as conn:
        if args.generate_template:
            out = generate_stratified_eval_template(conn, Path(args.template_out), total_size=args.sample_size)
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0

        report = evaluate_against_db(conn, Path(args.eval_csv))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
