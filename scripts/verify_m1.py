#!/usr/bin/env python3
"""End-to-end Milestone M1 acceptance verification script."""
from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import psycopg

from app.config import get_settings
from app.etl.cli import run_chain_pipeline


def snapshot_counts(conn: psycopg.Connection) -> dict[str, int]:
    tables = [
        "chains",
        "stores",
        "products",
        "product_name_observations",
        "store_prices",
        "price_history",
        "store_promo_flags",
        "ingestion_files",
    ]
    out: dict[str, int] = {}
    with conn.cursor() as cur:
        for t in tables:
            cur.execute(f"SELECT COUNT(*) FROM {t};")
            out[t] = int(cur.fetchone()[0])
        cur.execute("SELECT COUNT(*) FROM stores WHERE is_tracked = TRUE;")
        out["stores_tracked"] = int(cur.fetchone()[0])
    return out


def main() -> int:
    dsn = get_settings().psycopg_dsn
    with psycopg.connect(dsn) as conn:
        before = snapshot_counts(conn)

    # Re-run ingestion against the exact same downloaded files in raw/RAMI_LEVY/
    rerun_outcomes = run_chain_pipeline("RAMI_LEVY", skip_download=True)

    with psycopg.connect(dsn) as conn:
        after = snapshot_counts(conn)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, chain_id, file_name, file_type, file_published_at,
                       LEFT(file_hash, 16) || '...', status,
                       rows_read, rows_loaded, rows_rejected, invalid_ean13_check_count
                  FROM ingestion_files
                 ORDER BY id ASC;
                """
            )
            ing_rows = [
                {
                    "id": r[0],
                    "chain_id": r[1],
                    "file_name": r[2],
                    "file_type": r[3],
                    "file_published_at": str(r[4]),
                    "file_hash_prefix": r[5],
                    "status": r[6],
                    "rows_read": r[7],
                    "rows_loaded": r[8],
                    "rows_rejected": r[9],
                    "invalid_ean13_check_count": r[10],
                }
                for r in cur.fetchall()
            ]
            cur.execute(
                """
                SELECT id, sub_chain_id, store_code, name, address_raw, city, coord_source, is_tracked, last_synced_at
                  FROM stores
                 WHERE is_tracked = TRUE
                 ORDER BY store_code ASC;
                """
            )
            tracked_stores = [
                {
                    "id": r[0],
                    "sub_chain_id": r[1],
                    "store_code": r[2],
                    "name": r[3],
                    "address_raw": r[4],
                    "city": r[5],
                    "coord_source": r[6],
                    "is_tracked": r[7],
                    "last_synced_at": str(r[8]),
                }
                for r in cur.fetchall()
            ]

    assert before == after, f"Duplicate rows created on re-run! before={before} after={after}"
    assert all(o["status"] == "SKIPPED_DUPLICATE" for o in rerun_outcomes), rerun_outcomes

    # Check API (:8000) and Vite UI (:5173 + /api proxy)
    with httpx.Client(timeout=10.0) as client:
        r_health = client.get("http://localhost:8000/health")
        assert r_health.status_code == 200

        r_nearby = client.get(
            "http://localhost:8000/api/v1/stores/nearby",
            params={"lat": 32.0158, "lng": 34.7874, "radius_km": 5},
        )
        assert r_nearby.status_code == 200
        nearby = r_nearby.json()
        assert len(nearby) == 2

        r_milk = client.get(
            "http://localhost:8000/api/v1/products/search",
            params={"q": "חלב", "limit": 5, "lat": 32.0158, "lng": 34.7874, "radius_km": 5},
        )
        assert r_milk.status_code == 200
        milk_data = r_milk.json()
        assert len(milk_data["products"]) == 5
        assert all(len(p["store_prices"]) >= 1 for p in milk_data["products"])

        first_bc = milk_data["products"][0]["barcode"]
        r_bc_prices = client.get(
            f"http://localhost:8000/api/v1/products/{first_bc}/prices",
            params={"lat": 32.0158, "lng": 34.7874, "radius_km": 5},
        )
        assert r_bc_prices.status_code == 200

        r_fresh = client.get("http://localhost:8000/api/v1/system/freshness")
        assert r_fresh.status_code == 200

        # Verify Vite UI HTML and /api proxy on port 5173
        r_ui = client.get("http://localhost:5173/")
        assert r_ui.status_code == 200
        assert 'dir="rtl"' in r_ui.text and 'lang="he"' in r_ui.text

        r_ui_proxy = client.get(
            "http://localhost:5173/api/v1/products/search",
            params={"q": "חלב", "limit": 3, "lat": 32.0158, "lng": 34.7874, "radius_km": 5},
        )
        assert r_ui_proxy.status_code == 200
        assert len(r_ui_proxy.json()["products"]) == 3

    summary = {
        "counts_before_rerun": before,
        "counts_after_rerun": after,
        "zero_duplicates_verified": before == after,
        "rerun_outcomes": rerun_outcomes,
        "tracked_stores": tracked_stores,
        "ingestion_files": ing_rows,
        "nearby_stores_api": nearby,
        "milk_search_top3": milk_data["products"][:3],
        "freshness_api": r_fresh.json(),
        "ui_http_5173_ok": True,
        "ui_api_proxy_5173_ok": True,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
