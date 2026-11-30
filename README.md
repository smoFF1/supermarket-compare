# Israeli Supermarket Price Comparison Web App

A Mobile-First Hebrew (RTL) web application for comparing grocery prices across Israeli supermarkets and optimizing whole shopping baskets (single store vs. 2-store split after travel penalty).

## Current Status

- **M0 (Phase 0 — Data Verification):** Complete (`PHASE0_REPORT.md`).
- **M1 (Vertical Slice — 1 Chain):** Complete (`RAMI_LEVY` tracked stores in Holon, PostgreSQL 16 + PostGIS + `pg_trgm`, Alembic migrations, streaming XML ETL, FastAPI `/api/v1` endpoints, minimal React RTL UI, and `pytest` suite).
- **M2 & M2.1 (All v1 Chains, Promos, Freshness, Worker & Cleanup):** Complete (`RAMI_LEVY`, `YOHANANOF`, and `SHUFERSAL` grocery sub-chains across 60 OSM-geocoded stores in Holon, Bat Yam, Rishon LeZion, Azor, and Tel Aviv-Yafo; daily `PriceFull` + `PromoFull` ingestion with `ClubID 0` vs club-only badges; per-chain and per-store file-timestamp freshness; cross-chain `price_ratio_suspect` flagging; hardened local-only image serving; `run-daily` CLI + scheduled `worker` service; `docs/BASKET_COVERAGE.md`).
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
3. Run an immediate daily ingestion (`Stores` + `PriceFull` + `PromoFull` across all 60 tracked v1 stores):
   ```bash
   docker compose exec api python -m app.etl.cli run-daily --with-stores
   ```
4. Open:
   - **Web UI (Hebrew RTL):** `http://localhost:5173`
   - **REST API / OpenAPI docs:** `http://localhost:8000/docs`

## Running Tests

```bash
pytest -v
```

## Known Limitations (v1)

- **Loose / weighted items not supported in v1:** Fresh fruit, vegetables, and butcher-counter meat sold by weight (`bIsWeighted = 1`, which use chain-internal PLU codes rather than shared EAN barcodes) are excluded in v1.
- **Packaged products only in UI presets & sample basket:** Quick-search chips in the UI and the future M5 sample basket include packaged barcoded items only (where cross-chain barcode and unit-price comparisons are deterministic).
- **Coverage benchmark kept intact:** `data/owner_basket.csv` intentionally retains both packaged and loose items so `docs/BASKET_COVERAGE.md` transparently reports full household basket coverage per `SPEC.md`.

## Product Images

- **Disabled by default:** Outbound product image fetching (`IMAGE_FETCH_ENABLED`) is `false` by default in code, `.env.example`, and `docker-compose.yml` (both `api` and `worker` always run with `IMAGE_FETCH_ENABLED=false`). When disabled, no endpoint, worker job, or CLI command makes any outbound image request; products without a local file render built-in category SVG icons directly without 404 requests.
- **Manual one-off CLI only:** `python -m app.etl.cli cache-images` runs only when `IMAGE_FETCH_ENABLED=true` is explicitly set for that manual invocation (supporting `--limit` and `--barcodes-file`), identifies itself honestly via `User-Agent`, checks `robots.txt` once per run, enforces at most 1 request/second per host, and stops immediately on HTTP `403` or `429`.
- **Never committed to Git:** Cached image files under `raw/_images/` are excluded via `.gitignore` and are never committed to the repository.
- **Ownership & public deployments:** All product images and trademarks belong to their respective owners. Any public deployment keeps `IMAGE_FETCH_ENABLED=false` and may serve at most a small pre-warmed set of local thumbnails for demonstration.
- **Removal requests:** Rights holders can request immediate removal of any cached product thumbnail by opening an issue at <https://github.com/smoFF1/supermarket-compare/issues>.

## Data Source & Repository Notice

- **Retailer-published data:** All store, price, and promotion data processed by this application is published by Israeli supermarket chains under Israel's Food Law price-transparency regulations (*חוק קידום התחרות בענף המזון — שקיפות מחירים*).
- **No downloaded price dumps in Git:** This repository contains **no downloaded raw price/promotion files** (`samples/` and `raw/` are excluded via `.gitignore`); unit tests run only against tiny trimmed XML structure fixtures in `tests/fixtures/`.

## License

MIT (`LICENSE`).
