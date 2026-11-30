# Israeli Supermarket Price Comparison Web App

A Mobile-First Hebrew (RTL) web application for comparing grocery prices across Israeli supermarkets and optimizing whole shopping baskets (single store vs. 2-store split after travel penalty).

## Current Status

- **M0 (Phase 0 — Data Verification):** Complete (`PHASE0_REPORT.md`).
- **M1 (Vertical Slice — 1 Chain):** Complete (`RAMI_LEVY` tracked stores in Holon, PostgreSQL 16 + PostGIS + `pg_trgm`, Alembic migrations, streaming XML ETL, FastAPI `/api/v1` endpoints, minimal React RTL UI, and `pytest` suite).
- **M2 (All v1 Chains, Promos, Freshness & Worker):** Complete (`RAMI_LEVY`, `YOHANANOF`, and `SHUFERSAL` grocery sub-chains across 60 OSM-geocoded stores in Holon, Bat Yam, Rishon LeZion, Azor, and Tel Aviv-Yafo; daily `PriceFull` + `PromoFull` ingestion with `ClubID 0` vs club-only badges; per-chain freshness & stale warnings; `run-daily` CLI + scheduled `worker` service; `docs/BASKET_COVERAGE.md`).
- **M3–M5:** Pending (see `SPEC.md`).

## Running Locally with Docker Compose

1. Create `.env` from `.env.example` if it does not already exist (never overwrites existing local settings):
   ```bash
   [ -f .env ] || cp .env.example .env
   ```
   *(Local ports bind to `127.0.0.1` by default via `BIND_HOST=127.0.0.1`.)*
2. Build and start PostgreSQL (`db`), FastAPI (`api`), the scheduled ETL worker (`worker`), and the Vite React UI (`frontend`):
   ```bash
   docker compose up -d --build
   ```
3. Run an immediate daily ingestion (`Stores` + `PriceFull` + `PromoFull` across all 60 tracked v1 stores) and pre-cache local product images:
   ```bash
   docker compose exec api python -m app.etl.cli run-daily --with-stores
   docker compose exec api python -m app.etl.cli cache-images --min-chains 3
   ```
4. Open:
   - **Web UI (Hebrew RTL):** `http://localhost:5173`
   - **REST API / OpenAPI docs:** `http://localhost:8000/docs`

## Running Tests

```bash
pytest -v
```

## Data Source & Repository Notice

- **Retailer-published data:** All store, price, and promotion data processed by this application is published by Israeli supermarket chains under Israel's Food Law price-transparency regulations (*חוק קידום התחרות בענף המזון — שקיפות מחירים*).
- **No downloaded price dumps in Git:** This repository contains **no downloaded raw price/promotion files** (`samples/` and `raw/` are excluded via `.gitignore`); unit tests run only against tiny trimmed XML structure fixtures in `tests/fixtures/`.

## License

MIT (`LICENSE`).
