# Israeli Supermarket Price Comparison Web App

A Mobile-First Hebrew (RTL) web application for comparing grocery prices across Israeli supermarkets and optimizing whole shopping baskets (single store vs. 2-store split after travel penalty).

## Current Status

- **M0 (Phase 0 — Data Verification):** Complete (`PHASE0_REPORT.md`).
- **M1 (Vertical Slice — 1 Chain):** Complete (`RAMI_LEVY` tracked stores in Holon, PostgreSQL 16 + PostGIS + `pg_trgm`, Alembic migrations, streaming XML ETL, FastAPI `/api/v1` endpoints, minimal React RTL UI, and `pytest` suite).
- **M2–M5:** Pending (see `SPEC.md`).

## Running Locally with Docker Compose

1. Copy the example environment file:
   ```bash
   cp .env.example .env
   ```
2. Build and start PostgreSQL (`db`), FastAPI (`api`), and the Vite React UI (`frontend`):
   ```bash
   docker compose up -d --build
   ```
3. Download and ingest the tracked `RAMI_LEVY` stores:
   ```bash
   docker compose exec api python -m app.etl.cli run-chain --chain RAMI_LEVY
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
