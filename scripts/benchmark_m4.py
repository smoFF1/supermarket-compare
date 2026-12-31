#!/usr/bin/env python3
"""Milestone M4 Basket Optimizer Benchmark.

Modes:
  1. Default synthetic mode (offline, NumPy-core only):
     60 stores x 40 items over 200 iterations in pure int64 NumPy.
  2. --live-db mode (end-to-end HTTP + PostgreSQL + NumPy):
     Builds a realistic 40-item basket (exact barcodes, category targets, and forced substitutions)
     from live PostgreSQL data, prints EXPLAIN (ANALYZE, BUFFERS) for EXACT_PRICES_SQL and
     CANDIDATE_RANKING_SQL, and measures 30+ HTTP iterations against POST /api/v1/basket/optimize.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.optimizer.engine import optimize_matrix  # noqa: E402
from app.optimizer.schemas import BasketOptimizeRequest  # noqa: E402
from app.optimizer.service import (  # noqa: E402
    BLOCKED_SUBSTITUTION_CATEGORIES,
    CANDIDATE_RANKING_SQL,
    CANDIDATE_STORES_SQL,
    EXACT_PRICES_SQL,
    ProductMeta,
    _row_to_product_meta,
    prepare_queries_and_candidate_params,
)


def _percentile_ms(sorted_samples_ms: list[float], pct: float) -> float:
    if not sorted_samples_ms:
        return 0.0
    arr = np.asarray(sorted_samples_ms, dtype=np.float64)
    return float(np.percentile(arr, pct))


def run_synthetic_numpy_benchmark(
    num_stores: int = 60,
    num_items: int = 40,
    iterations: int = 200,
    warmup: int = 15,
) -> int:
    rng = np.random.default_rng(20261231)

    # Realistic agorot prices (4.90 NIS .. 59.90 NIS) with ~88% per-store item coverage across 6 chains
    base_prices = rng.integers(490, 5990, size=(1, num_items), dtype=np.int64)
    deltas = rng.integers(-250, 350, size=(num_stores, num_items), dtype=np.int64)
    cost_agorot = np.maximum(np.int64(190), base_prices + deltas)
    valid_mask = rng.random((num_stores, num_items)) < 0.88

    store_ids = np.arange(101, 101 + num_stores, dtype=np.int64)
    distances_km = np.round(rng.uniform(0.35, 4.95, size=num_stores), 2)
    chains_cycle = ["RAMI_LEVY", "SHUFERSAL", "YOCHANANOF", "VICTORY", "OSHER_AD", "CARREFOUR"]
    chain_ids = [chains_cycle[i % len(chains_cycle)] for i in range(num_stores)]

    last_result = None
    for _ in range(warmup):
        last_result = optimize_matrix(
            cost_agorot=cost_agorot,
            valid_mask=valid_mask,
            store_ids=store_ids,
            distances_km=distances_km,
            chain_ids=chain_ids,
            max_stores=2,
            travel_penalty_agorot=1500,
            missing_policy="SUBSTITUTE",
        )

    samples_ms: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter()
        last_result = optimize_matrix(
            cost_agorot=cost_agorot,
            valid_mask=valid_mask,
            store_ids=store_ids,
            distances_km=distances_km,
            chain_ids=chain_ids,
            max_stores=2,
            travel_penalty_agorot=1500,
            missing_policy="SUBSTITUTE",
        )
        samples_ms.append((time.perf_counter() - t0) * 1000.0)

    samples_ms.sort()
    assert last_result is not None
    pairs_count = num_stores * (num_stores - 1) // 2

    print("=== M4 Basket Optimizer Benchmark [NumPy-core only] ===")
    print("NOTE: Pure in-memory NumPy int64 engine only (excludes HTTP, FastAPI, and PostgreSQL I/O).")
    print(
        f"Matrix: {num_stores} stores x {num_items} items "
        f"({pairs_count} 2-store pairs) | Iterations: {iterations} (warmup: {warmup})"
    )
    print(
        f"Sample outcome: recommendation={last_result.recommendation}, "
        f"single_cov={last_result.best_single_store.covered_count if last_result.best_single_store else 0}/{num_items}, "
        f"split_cov={last_result.best_two_store_split.covered_count if last_result.best_two_store_split else 0}/{num_items}"
    )
    print(
        f"Latency (ms): min={samples_ms[0]:.3f} | "
        f"median={statistics.median(samples_ms):.3f} | "
        f"mean={statistics.fmean(samples_ms):.3f} | "
        f"P95={_percentile_ms(samples_ms, 95):.3f} | "
        f"P99={_percentile_ms(samples_ms, 99):.3f} | "
        f"max={samples_ms[-1]:.3f}"
    )
    return 0


def _build_live_db_basket_and_explain(radius_km: float) -> tuple[dict[str, Any], float, int]:
    from sqlalchemy import text

    from app.db import SessionLocal

    with SessionLocal() as db:
        # Locate densest tracked active city cluster (without printing raw coordinates)
        city_row = db.execute(
            text(
                """
                SELECT COALESCE(s.city, 'UNKNOWN') AS city_name,
                       COUNT(*) AS cnt,
                       ROUND(AVG(ST_Y(s.location::geometry))::numeric, 4) AS center_lat,
                       ROUND(AVG(ST_X(s.location::geometry))::numeric, 4) AS center_lng
                  FROM stores s
                  JOIN chains c ON c.chain_id = s.chain_id
                 WHERE s.is_tracked = TRUE
                   AND c.is_active = TRUE
                   AND s.location IS NOT NULL
                   AND s.last_file_published_at IS NOT NULL
                 GROUP BY COALESCE(s.city, 'UNKNOWN')
                 ORDER BY cnt DESC, city_name ASC
                 LIMIT 1;
                """
            )
        ).mappings().first()

        if city_row is None:
            raise RuntimeError("No active tracked stores with published price files found in PostgreSQL.")

        lat = float(city_row["center_lat"])
        lng = float(city_row["center_lng"])
        eff_radius = radius_km
        cand_stores = db.execute(
            text(CANDIDATE_STORES_SQL),
            {"lat": lat, "lng": lng, "radius_m": eff_radius * 1000.0, "excluded_chain_ids": []},
        ).mappings().all()

        if len(cand_stores) < 4 and eff_radius < 15.0:
            eff_radius = 15.0
            cand_stores = db.execute(
                text(CANDIDATE_STORES_SQL),
                {"lat": lat, "lng": lng, "radius_m": eff_radius * 1000.0, "excluded_chain_ids": []},
            ).mappings().all()

        store_ids = [int(r["store_id"]) for r in cand_stores]
        if not store_ids:
            raise RuntimeError("No candidate stores found within benchmark radius.")

        print(
            f"Live DB cluster: city={city_row['city_name']!r}, "
            f"candidate_stores={len(store_ids)} (radius_km={eff_radius})"
        )

        # 1) ~18 widely stocked EXACT_BARCODE items
        common_bcs = db.execute(
            text(
                """
                SELECT v.barcode, COUNT(DISTINCT v.store_id) AS store_cnt
                  FROM v_current_prices v
                 WHERE v.store_id = ANY(CAST(:store_ids AS integer[]))
                   AND v.barcode ~ '^(\\d{8}|\\d{13})$'
                 GROUP BY v.barcode
                 ORDER BY store_cnt DESC, v.barcode ASC
                 LIMIT 24;
                """
            ),
            {"store_ids": store_ids},
        ).mappings().all()

        items: list[dict[str, Any]] = []
        used_barcodes: set[str] = set()
        for idx, row in enumerate(common_bcs[:18]):
            bc = str(row["barcode"])
            used_barcodes.add(bc)
            items.append(
                {
                    "item_type": "EXACT_BARCODE",
                    "barcode": bc,
                    "quantity": (idx % 3) + 1,
                    "allow_substitute": True,
                    "client_item_id": f"exact-{idx + 1}",
                }
            )

        # 2) ~10 forced-substitution EXACT_BARCODE items (sparse/single-store in substitutable categories)
        blocked_list = sorted(BLOCKED_SUBSTITUTION_CATEGORIES)
        sparse_bcs = db.execute(
            text(
                """
                SELECT p.barcode,
                       p.category_slug,
                       COUNT(DISTINCT v.store_id) FILTER (
                         WHERE v.store_id = ANY(CAST(:store_ids AS integer[]))
                       ) AS local_cnt
                  FROM products p
                  LEFT JOIN v_current_prices v ON v.barcode = p.barcode
                 WHERE p.barcode ~ '^(\\d{8}|\\d{13})$'
                   AND p.category_slug IS NOT NULL
                   AND NOT (p.category_slug = ANY(CAST(:blocked AS text[])))
                   AND p.size_conflict = FALSE
                   AND p.classification_status <> 'NEEDS_REVIEW'
                   AND (
                     (p.normalized_unit IN ('g', 'ml') AND p.normalized_amount > 0)
                     OR (p.normalized_unit = 'unit' AND p.pack_count >= 1)
                   )
                   AND EXISTS (
                     SELECT 1
                       FROM v_current_prices v2
                      WHERE v2.store_id = ANY(CAST(:store_ids AS integer[]))
                        AND v2.category_slug = p.category_slug
                        AND v2.barcode <> p.barcode
                   )
                 GROUP BY p.barcode, p.category_slug
                HAVING COUNT(DISTINCT v.store_id) FILTER (
                         WHERE v.store_id = ANY(CAST(:store_ids AS integer[]))
                       ) < :max_sparse_cnt
                 ORDER BY local_cnt ASC, p.barcode ASC
                 LIMIT 20;
                """
            ),
            {
                "store_ids": store_ids,
                "blocked": blocked_list,
                "max_sparse_cnt": max(1, len(store_ids) // 2),
            },
        ).mappings().all()

        sub_categories: set[str] = set()
        for row in sparse_bcs:
            if len(items) >= 28:
                break
            bc = str(row["barcode"])
            if bc in used_barcodes:
                continue
            used_barcodes.add(bc)
            sub_categories.add(str(row["category_slug"]))
            items.append(
                {
                    "item_type": "EXACT_BARCODE",
                    "barcode": bc,
                    "quantity": 1,
                    "allow_substitute": True,
                    "client_item_id": f"forced-sub-{len(items) + 1}",
                }
            )

        # 3) Fill remaining slots up to 40 with distinct CATEGORY items (and fallback exact items if <12 categories)
        cat_rows = db.execute(
            text(
                """
                SELECT c.slug,
                       c.default_unit,
                       COUNT(DISTINCT v.barcode) AS prod_cnt
                  FROM categories c
                  JOIN v_current_prices v ON v.category_slug = c.slug
                 WHERE c.slug <> 'other'
                   AND v.store_id = ANY(CAST(:store_ids AS integer[]))
                   AND v.size_conflict = FALSE
                   AND v.classification_status <> 'NEEDS_REVIEW'
                 GROUP BY c.slug, c.default_unit
                 ORDER BY prod_cnt DESC, c.slug ASC
                 LIMIT 25;
                """
            ),
            {"store_ids": store_ids},
        ).mappings().all()

        cat_slugs_used: set[str] = set()
        for row in cat_rows:
            if len(items) >= 40:
                break
            slug = str(row["slug"])
            unit = str(row["default_unit"])
            target_amt = 1000.0 if unit in ("g", "ml") else 4.0
            cat_slugs_used.add(slug)
            items.append(
                {
                    "item_type": "CATEGORY",
                    "category_slug": slug,
                    "target_amount": target_amt,
                    "target_unit": unit,
                    "filters": {},
                    "client_item_id": f"cat-{slug}",
                }
            )

        # Pad to 40 items with additional distinct barcodes if DB has fewer than 12 populated categories
        if len(items) < 40:
            extra_bcs = db.execute(
                text(
                    """
                    SELECT DISTINCT v.barcode
                      FROM v_current_prices v
                     WHERE v.store_id = ANY(CAST(:store_ids AS integer[]))
                       AND v.barcode ~ '^(\\d{8}|\\d{13})$'
                     ORDER BY v.barcode ASC
                     LIMIT 80;
                    """
                ),
                {"store_ids": store_ids},
            ).mappings().all()
            for row in extra_bcs:
                if len(items) >= 40:
                    break
                bc = str(row["barcode"])
                if bc in used_barcodes:
                    continue
                used_barcodes.add(bc)
                items.append(
                    {
                        "item_type": "EXACT_BARCODE",
                        "barcode": bc,
                        "quantity": 1,
                        "allow_substitute": True,
                        "client_item_id": f"pad-exact-{len(items) + 1}",
                    }
                )

        payload = {
            "location": {"lat": lat, "lng": lng, "radius_km": eff_radius},
            "constraints": {
                "max_stores": 2,
                "travel_penalty_nis": 0,
                "missing_policy": "SUBSTITUTE",
                "excluded_chain_ids": [],
            },
            "items": items,
        }

        req_model = BasketOptimizeRequest.model_validate(payload)
        exact_bcs_param = sorted(used_barcodes)
        products_by_barcode: dict[str, ProductMeta] = {}
        if exact_bcs_param:
            prod_rows = db.execute(
                text(
                    """
                    SELECT barcode,
                           display_name,
                           brand,
                           category_slug,
                           normalized_amount,
                           normalized_unit,
                           pack_count,
                           size_conflict,
                           classification_status,
                           price_ratio_suspect,
                           attributes
                      FROM products
                     WHERE barcode = ANY(CAST(:barcodes AS text[]));
                    """
                ),
                {"barcodes": exact_bcs_param},
            ).mappings()
            for pr in prod_rows:
                meta = _row_to_product_meta(pr)
                products_by_barcode[meta.barcode] = meta

            explain_exact = db.execute(
                text("EXPLAIN (ANALYZE, BUFFERS) " + EXACT_PRICES_SQL),
                {"store_ids": store_ids, "exact_barcodes": exact_bcs_param},
            ).all()
            print("\n=== EXPLAIN (ANALYZE, BUFFERS) — Query A: EXACT_PRICES_SQL ===")
            for er in explain_exact:
                print(er[0])

        _, _, cand_params = prepare_queries_and_candidate_params(
            db=db,
            payload=req_model,
            store_ids=store_ids,
            products_by_barcode=products_by_barcode,
        )
        if cand_params is not None:
            explain_cand = db.execute(
                text("EXPLAIN (ANALYZE, BUFFERS) " + CANDIDATE_RANKING_SQL),
                cand_params,
            ).all()
            print("\n=== EXPLAIN (ANALYZE, BUFFERS) — Query B: CANDIDATE_RANKING_SQL ===")
            for er in explain_cand:
                print(er[0])

        db.rollback()
        return payload, eff_radius, len(store_ids)


def run_live_db_benchmark(base_url: str, iterations: int, warmup: int, radius_km: float) -> int:
    import httpx

    if iterations < 30:
        raise ValueError("--iterations in --live-db mode must be >= 30")

    payload, eff_radius, store_count = _build_live_db_basket_and_explain(radius_km=radius_km)
    url = f"{base_url.rstrip('/')}/api/v1/basket/optimize"

    samples_ms: list[float] = []
    last_json: dict[str, Any] = {}
    with httpx.Client(timeout=20.0) as client:
        for i in range(warmup):
            resp = client.post(url, json=payload)
            if resp.status_code != 200:
                raise RuntimeError(f"Warmup request {i + 1} failed ({resp.status_code}): {resp.text}")
            last_json = resp.json()

        for i in range(iterations):
            t0 = time.perf_counter()
            resp = client.post(url, json=payload)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if resp.status_code != 200:
                raise RuntimeError(f"Timed request {i + 1} failed ({resp.status_code}): {resp.text}")
            samples_ms.append(elapsed_ms)
            last_json = resp.json()

    samples_ms.sort()
    p95_ms = _percentile_ms(samples_ms, 95)
    print("\n=== M4 End-to-End Live Benchmark [HTTP + FastAPI + PostgreSQL + NumPy] ===")
    print(
        f"Endpoint: POST {url} | Basket items: {len(payload['items'])} | "
        f"Candidate stores: {store_count} (radius={eff_radius}km) | "
        f"Iterations: {iterations} (warmup: {warmup})"
    )
    print(
        f"Outcome: recommendation={last_json.get('recommendation')}, "
        f"unpriced_items={len(last_json.get('unpriced_items', []))}"
    )
    print(
        f"Latency (ms): min={samples_ms[0]:.2f} | "
        f"median={statistics.median(samples_ms):.2f} | "
        f"mean={statistics.fmean(samples_ms):.2f} | "
        f"P95={p95_ms:.2f} | "
        f"P99={_percentile_ms(samples_ms, 99):.2f} | "
        f"max={samples_ms[-1]:.2f}"
    )
    print(f"SPEC Section 12 target (P95 < 300ms): {'PASS' if p95_ms < 300.0 else 'NEEDS_CALIBRATION'}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Milestone M4 Basket Optimizer Benchmark")
    parser.add_argument(
        "--live-db",
        action="store_true",
        help="Run end-to-end HTTP + live PostgreSQL benchmark and print EXPLAIN ANALYZE",
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="Running FastAPI base URL for --live-db mode (default: http://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--iterations",
        type=int,
        default=0,
        help="Timed iterations (defaults: 200 for synthetic NumPy, 35 for --live-db)",
    )
    parser.add_argument(
        "--radius-km",
        type=float,
        default=5.0,
        help="Search radius in km for --live-db mode (default: 5.0)",
    )
    args = parser.parse_args()

    if args.live_db:
        iters = args.iterations if args.iterations > 0 else 35
        return run_live_db_benchmark(
            base_url=args.base_url,
            iterations=iters,
            warmup=5,
            radius_km=args.radius_km,
        )

    iters = args.iterations if args.iterations > 0 else 200
    return run_synthetic_numpy_benchmark(iterations=iters)


if __name__ == "__main__":
    raise SystemExit(main())
