# SPEC v2.3: Israeli Supermarket Price Comparison Web App

Personal & Portfolio Project · Ready for Antigravity · Version 2.3 · 2026-11-28

This English file is the canonical specification. User-facing UI strings stay in Hebrew (RTL).

### Changelog (M1–M3 — Post-Implementation Calibrations)

- **M1–M2 active v1 chains & local image cache:** Finalized active Holon-area v1 scope at 60 tracked stores across `RAMI_LEVY` (12), `YOHANANOF` (8), and `SHUFERSAL` (40); daily `15:00` `Asia/Jerusalem` `PriceFull` + `PromoFull` sync; local-disk packshot cache (`IMAGE_FETCH_ENABLED=false` by default) with category icon fallback.
- **M2.1–M2.2 Overpass coordinates & `price_ratio_suspect`:** Refined store coordinates via OpenStreetMap Overpass (`match_quality` = `precise` vs `needs_manual_check`), excluded never-synced stores from freshness/nearby endpoints, stripped promo text markers from canonical product names, and added `products.price_ratio_suspect` (`> 2.5x` cross-chain price spread) to flag single-unit vs multipack barcode collisions.
- **M3 taxonomy, deterministic pre-classifier & provenance columns:** Seeded 50 canonical categories (`49` + `other`) in `data/categories.csv`; added `products.classification_source` (`NONE` / `DETERMINISTIC` / `LLM` / `MANUAL`, protecting `MANUAL` overrides on re-ingestion) and `products.review_reason` (`LOW_CONFIDENCE` / `PRICE_OUTLIER` / `INVALID_SCHEMA`); added a conservative unit-gated deterministic pre-classifier (`confidence_score = 1.00`) ahead of the LLM worker.
- **M3 OpenAI-compatible `.env` LLM worker & calibrated outlier bounds:** Implemented generic OpenAI-compatible batch classifier (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_BATCH_SIZE=50`, `LLM_RPM_LIMIT`, `LLM_REASONING_EFFORT`, closed 8-key explicit `attributes`, active multi-chain priority ordering, per-batch DB commits), verified on Free-Tier Gemini (`0` NIS, `100%` of `26,461` active products classified). Calibrated Section 5.4 statistical price-outlier bounds (`[to calibrate]`) to **`< 0.2x` or `> 5.0x`** of category median computed over **distinct active barcodes** (`min_category_barcodes = 5`, `price_per_100` for `g`/`ml` and `price_per_unit` for `unit`).

### Changelog (M4 — Post-Implementation Calibrations)

- **M4 travel penalty & coverage-first ranking:** Owner-approved default `travel_penalty_nis = 0`; non-zero penalties remain supported by the request field. Ranking is coverage-first (`covered_count DESC, total_agorot ASC, distance_km ASC, store_id ASC`), recommends `SPLIT_FOR_COVERAGE` when a 2-store split improves coverage or is the only eligible option, and returns `partial_coverage_alternatives` with up to 3 cheaper lower-coverage choices deduplicated by chain/chain-pair, each carrying `is_partial_coverage` and `missing_items`.
- **M4 exact-item-set savings:** `gross_savings` and `net_savings` are calculated only when the best single store and 2-store split cover the identical item set; split search for savings includes same-set pairs so a cheaper different-set pair cannot hide a valid saving split.
- **M4 substitution safety:** Auto-substitution blocks `baby_formula_food`, `baby_diapers_wipes`, `personal_care_hygiene`, `cleaning_household`, `paper_disposables`, `sauces_condiments`, `beverages_alcohol`, and `other`; preserves `gluten_free`, `lactose_free`, `sugar_free`, `fat_percent`, and `diet_type`; returns `EXACT_BARCODE` `price_warning` on suspect barcode mismatches; allows `g`/`ml` `target_unit` independently of `categories.default_unit`; unmatched items remain in `unpriced_items`.
- **M4 verification:** Local Docker PostGIS benchmark run: 40 items / 28 candidate stores in Tel Aviv-Yafo / 5 km radius, P95 `168.61 ms` (35 timed iterations after 5 warm-ups); explicitly scoped to this local test environment and run. Zero new DB index migrations were required.

### Changelog (v2.3 — Post-Phase 0 Calibration)

- **XML field names & Stores parser:** Price timestamp tag updated to `<PriceUpdateTime>` (not `PriceUpdateDate`); manufacturer tags documented as `<ManufactureName>`, `<ManufactureCountry>`, `<ManufactureItemDescription>`; `Stores` parser matches tags case-insensitively (`SubChainID`/`SubChainId`, `ZIPCode`/`ZipCode`) and accepts root `<Root>` or `<Chain>`.
- **Barcode normalization (Section 5.2):** Digits only with `bIsWeighted == 0`; keep length 13 (counting invalid EAN-13 check digits separately) and length 8; left-pad length 10–12 with zeros to 13 and keep only if the EAN-13 check digit is valid; reject and count all other codes (internal PLUs). Canonical barcode is 13 digits (8 for EAN-8).
- **Chains & scraper version:** Replaced deprecated `VICTORY` with `VICTORY_NEW_SOURCE`; pinned `il-supermarket-scraper==1.1.2`.
- **Ingestion scope & test fixtures:** Ingest files only for `is_tracked` stores (plus `Stores` files); exclude `samples/` (2+ GB) via `.gitignore` and use small trimmed fixtures in `tests/fixtures/`.
- **Daily `PriceFull`-only ingestion in v1:** Ingest the latest `PriceFull` per tracked store once daily (e.g. `15:00` local `[to calibrate]`), with `publish_cadence_hours = 24` for all chains. Defer `Price` (delta) ingestion to v1.5 behind `use_price_deltas=false` and remove delta tests from M2 acceptance.
- **Promotions (`PromoFull` daily, tracked stores only):** Support both `Promotion/Groups/Group/PromotionItems/PromotionItem` and legacy `Promotion/PromotionItems/Item` schemas; `ClubID` `0` sets the `"יש מבצע בסניף"` badge, while club-only promos store their `club_id` and show only a separate `"מבצע מועדון"` ("club promo") badge.
- **Package size resolution (Sections 5.3 & 10):** Use `UnitQty` with fallback to `UnitOfMeasure` when `UnitQty` is `'לא ידוע'`; treat `UnitQty = 'יחידות'` with `Quantity = 0` as `pack_count = 1`; still run the name regex on `unit`-resolved items; resolve product size by cross-chain majority vote (preferring `g`/`ml` over `unit`, and preferring names from chains that do not truncate at 20 characters); mark contradictory sizes `size_conflict` (excluded from category ranking); clarify that deterministic coverage is not accuracy.
- **Stores metadata & sub-chains:** Documented `<City>` formats (CBS numeric codes in 3 chains, `'0'` in Yohananof with 26/51 `'unknown'` addresses, Hebrew names in Victory), coordinates from `data/store_coordinates.csv`, and owner-selected sub-chain tracking for Shufersal's 11 sub-chains.
- **Updated A3 metric & `data/owner_basket.csv`:** Replaced A3 with (a) per-chain share of barcodes present in ≥2 other chains and (b) coverage on `data/owner_basket.csv` split into packaged items (`>= 70%` in ≥2 chains `[to calibrate]`) vs. loose/weighted items (reported only).
- **M1 `<ItemStatus>` audit & Holon v1 data scope:** Added `<ItemStatus>` per-chain value-count inspection to M1; clarified that the app supports any user-selected location while v1 data covers tracked stores in the Holon area (`data/store_coordinates.csv`).

## 0. Instructions for the Coding Agent

- Work one milestone at a time. At the end of each milestone, stop, run all acceptance criteria, and report what passed and what failed.
- At the end of each milestone, commit with a message starting with the milestone name (e.g. 'M2: ...').
- Do not invent XML fields or file structures. Every assumption about XML files is listed in Section 2 and must be verified against real files in `samples/`.
- If a real file contradicts this specification: stop, report the exact discrepancy, and do not guess.
- If a decision is ambiguous or not covered by this specification: stop and ask the project owner before continuing. The owner is not a developer. Present the options in plain Hebrew with a recommended default, and show full error output, logs and technical details separately and in full (never hide or summarize them away).
- All parsing and optimization logic must include `pytest` unit tests running against real sample data (small trimmed fixtures in `tests/fixtures/`; `samples/` is excluded via `.gitignore`).
- Store API keys strictly in `.env` (excluded from Git via `.gitignore`). Never hardcode LLM model names in source code; configure provider and model via environment variables.
- Values marked `[to calibrate]` are initial defaults that must be verified against real data and adjusted if needed.

## 1. Goal & Scope

### Goal

A Mobile-First (Hebrew RTL) web application where users build a grocery basket and find the cheapest way to buy it locally: either at a single supermarket or split across two supermarkets after accounting for a travel/switching penalty. The core value is **whole-basket optimization**, not single-item lookups.

### In Scope (v1)

- Daily download and parsing of `Stores`, `PriceFull` (latest file per tracked store, once a day), and `PromoFull` (once a day, tracked stores only) files from 3-4 chains.
- Hebrew product search by name (`pg_trgm` trigram similarity on normalized text).
- 30-50 canonical product categories with comparison by normalized price per 100g / 100ml (or per unit for unit-based targets).
- Shopping basket supporting both exact barcode items and flexible category items with target quantities.
- Basket optimizer: cheapest single store vs. optimal 2-store split with a configurable travel penalty.
- "Promo available in store" badge for `ClubID` `0` (all customers) promotions, and a separate "club promo" badge for club-only promotions (flag only; no promotion-rule calculation in v1).
- Data freshness indicators and legal/accuracy disclaimers.
- User location via browser geolocation or a city selection from a static list (Section 9).

### Out of Scope for v1 (v1.5+)

Barcode scanner, `Price` (delta) ingestion (behind config flag `use_price_deltas=false`), price history charts, 3-store splits, promotion rule engine, vector search (embeddings), free-text address geocoding at runtime, loose/weighted items without standard barcodes, user accounts, push/email alerts, native mobile apps, monitoring dashboard.

### Chains & Geographic Area

Final selection is locked after Milestone M0 (Section 12). Candidate chains: `SHUFERSAL`, `RAMI_LEVY`, `YOHANANOF`, `OSHER_AD`, `VICTORY_NEW_SOURCE` (`VICTORY` is deprecated in `il-supermarket-scraper==1.1.2`). Selection criteria: chains the project owner actually shops at, stable scraper coverage, and branches in the target area. Avoid `Bareket` and `Quik` (documented as unstable in the scraper README). Shufersal has 11 sub-chains (including pharmacies): only sub-chains selected by the owner are tracked.

The application must work for any user-selected location, but v1 data covers only tracked stores in the **Holon area** (the owner shops at Rami Levy and Yohananof in Holon). Tracked stores (`is_tracked = TRUE`) are strictly the stores whose coordinates exist in `data/store_coordinates.csv`.

## 2. Assumptions Requiring Verification (Phase 0)

Every assumption below was verified during M0 and documented with concrete numbers in `PHASE0_REPORT.md`.

| # | Assumption | Verification Method | Phase 0 Outcome / Rule |
| --- | --- | --- | --- |
| A1 | `<PriceUpdateTime>` (not `PriceUpdateDate`) reflects when a price actually changed | Per chain: date distribution across a full `PriceFull` file, across at least 3 stores | `last_seen_at` remains the freshness source of truth; `<PriceUpdateTime>` is informational only |
| A2 | Barcodes are standard EAN-13 | Distribution by length, leading zeros, non-digits, `ItemType`, and `bIsWeighted` values | Updated normalization rules in Section 5.2 (10–12 digit leading-zero pad + EAN-13 check digit) |
| A3 | Cross-chain comparability supports basket comparison | (a) Per-chain share of barcodes present in at least 2 other chains (as in `PHASE0_REPORT.md`); (b) basket coverage test on `data/owner_basket.csv` reporting (i) packaged items and (ii) loose/weighted items separately | Target for packaged items `>= 70%` found in at least 2 chains `[to calibrate]`; loose/weighted items are reported only (out of v1 scope due to chain-internal codes) |
| A4 | `Quantity`, `UnitQty`, `UnitOfMeasure` suffice to compute weight/volume for most items | Percentage of items yielding `normalized_amount` without regex or LLM | Use `UnitQty` with `UnitOfMeasure` fallback when `UnitQty` is `'לא ידוע'`; run regex on `unit`-resolved items (Section 5.3) |
| A5 | Name or weight contradictions exist for the same barcode across chains | Cross-chain comparison by barcode | Enforce canonical selection and `size_conflict` rules (Sections 5.2 & 5.3) |
| A6 | Publishing cadence supports daily `PriceFull` ingestion | Filename timestamps across available files | v1 ingests `PriceFull` once daily (`publish_cadence_hours = 24`); `Price` deltas moved to v1.5 (`use_price_deltas=false`) because Victory hourly `Price` files are full-catalog dumps, Rami Levy `Price` files re-emit ~900 items with almost no price changes, and Shufersal keeps one `Price` file per store |
| A7 | Encoding and compression formats are uniform | Detect compression type and character encoding per file | Auto-detect in parser (Section 5.1) |
| A8 | Some portals block non-Israeli IPs | Download locally in Israel; run a one-time check from the target server before deployment | Host or run the downloader from an Israeli IP |
| A9 | `Stores` XML contains street addresses without coordinates | Inspect `Stores` XML fields | `<City>` is a CBS numeric code in 3 chains, `'0'` in Yohananof (26/51 stores have `Address` `'unknown'`), Hebrew names in Victory; coordinates provided via `data/store_coordinates.csv` (Section 11) |

## 3. Architecture

In v1, everything runs locally via Docker Compose. Public deployment happens in M5 on a single server located in Israel, avoiding IP blocks and cross-server data transfer complexity.

```text
[Scheduler] -> [Downloader] -> [raw files + hash] -> [Parser/ETL] -> [PostgreSQL + PostGIS + pg_trgm]
                                                       |                       |
                                           [LLM classifier worker]        [FastAPI] -> [React PWA]
```

| Component | Technology | Notes |
| --- | --- | --- |
| Downloader | Python, pinned `il-supermarket-scraper==1.1.2`, output to disk | Wrapped in a custom `Downloader` interface for replaceability; custom Adapter only for broken/missing chains |
| ETL | Python, `lxml` (`iterparse`), `psycopg` | Streaming XML parser, bulk `COPY` to staging temp table |
| Database | PostgreSQL 16 + PostGIS + `pg_trgm` | No `pgvector`, Redis, or Kafka in v1 |
| API | FastAPI, Pydantic v2, SQLAlchemy 2, Alembic | Schema changes managed via Alembic migrations |
| Frontend | React, TypeScript, Vite, TailwindCSS, PWA | Hebrew RTL by default, Mobile-First |
| Scheduler | APScheduler or system cron | `PriceFull` and `PromoFull` once daily (e.g. `15:00` local `[to calibrate]`); `Stores` weekly; `use_price_deltas=false` in v1 |

## 4. Data Model

```sql
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE chains (
  chain_id VARCHAR(20) PRIMARY KEY,
  name_he VARCHAR(100) NOT NULL,
  scraper_key VARCHAR(60) NOT NULL,
  publish_cadence_hours INT,              -- 24 for all chains in v1
  is_active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE stores (
  id SERIAL PRIMARY KEY,
  chain_id VARCHAR(20) NOT NULL REFERENCES chains(chain_id),
  sub_chain_id VARCHAR(20) NOT NULL,
  store_code VARCHAR(20) NOT NULL,        -- normalized: leading zeros stripped
  name VARCHAR(150) NOT NULL,
  address_raw VARCHAR(255),
  city VARCHAR(100),
  location GEOGRAPHY(POINT, 4326),
  coord_source VARCHAR(30),               -- manual / osm / govmap / other
  is_tracked BOOLEAN NOT NULL DEFAULT FALSE,
  last_synced_at TIMESTAMPTZ,
  UNIQUE (chain_id, sub_chain_id, store_code)
);
CREATE INDEX idx_stores_location ON stores USING GIST (location);

CREATE TABLE categories (
  slug VARCHAR(80) PRIMARY KEY,
  parent_slug VARCHAR(80) REFERENCES categories(slug),
  name_he VARCHAR(100) NOT NULL,
  default_unit VARCHAR(10) NOT NULL       -- g / ml / unit
);

CREATE TABLE products (
  barcode VARCHAR(20) PRIMARY KEY,        -- canonical 13 digits (8 for EAN-8) per Section 5.2
  display_name VARCHAR(255) NOT NULL,
  search_text TEXT NOT NULL,              -- normalized search string (Section 6)
  manufacturer VARCHAR(150),              -- from <ManufactureName>
  brand VARCHAR(100),
  category_slug VARCHAR(80) REFERENCES categories(slug),
  normalized_amount NUMERIC(10,2),        -- TOTAL net content of the whole package in base unit; NULL if unknown (Section 5.3)
  normalized_unit VARCHAR(10),            -- g / ml / unit
  pack_count INT NOT NULL DEFAULT 1,      -- number of consumer units in the package (Section 5.3)
  size_source VARCHAR(20) NOT NULL DEFAULT 'NONE', -- XML_FIELDS / NAME_REGEX / NONE
  size_conflict BOOLEAN NOT NULL DEFAULT FALSE,    -- TRUE when chains disagree on size; excluded from category ranking
  attributes JSONB NOT NULL DEFAULT '{}'::jsonb,
  classification_status VARCHAR(20) NOT NULL DEFAULT 'PENDING', -- PENDING / DONE / NEEDS_REVIEW / FAILED
  confidence_score NUMERIC(3,2),
  enrichment_version INT NOT NULL DEFAULT 1,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_products_search_trgm ON products USING GIN (search_text gin_trgm_ops);
CREATE INDEX idx_products_category ON products (category_slug);

-- Raw per-chain observations for the same barcode
CREATE TABLE product_name_observations (
  chain_id VARCHAR(20) NOT NULL REFERENCES chains(chain_id),
  barcode VARCHAR(20) NOT NULL REFERENCES products(barcode) ON DELETE CASCADE,
  raw_name VARCHAR(255) NOT NULL,
  quantity NUMERIC(10,3),
  unit_of_measure VARCHAR(50),
  unit_qty VARCHAR(50),
  last_seen_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (chain_id, barcode)
);

CREATE TABLE store_prices (
  store_id INT NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
  barcode VARCHAR(20) NOT NULL REFERENCES products(barcode) ON DELETE CASCADE,
  price NUMERIC(10,2) NOT NULL CHECK (price > 0),
  price_updated_at TIMESTAMPTZ,           -- from <PriceUpdateTime> (converted from Asia/Jerusalem); informational only (A1)
  last_seen_at TIMESTAMPTZ NOT NULL,      -- updated whenever the item appears in a processed PriceFull file (or Price delta in v1.5)
  PRIMARY KEY (store_id, barcode)
);
CREATE INDEX idx_store_prices_barcode_price ON store_prices (barcode, price);

CREATE TABLE price_history (
  id BIGSERIAL PRIMARY KEY,
  store_id INT NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
  barcode VARCHAR(20) NOT NULL REFERENCES products(barcode) ON DELETE CASCADE,
  old_price NUMERIC(10,2),
  new_price NUMERIC(10,2) NOT NULL,
  valid_from TIMESTAMPTZ,                 -- effective timestamp from XML (<PriceUpdateTime>) if present
  recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_price_history_lookup ON price_history (barcode, store_id, recorded_at DESC);

CREATE TABLE store_promo_flags (
  store_id INT NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
  barcode VARCHAR(20) NOT NULL,
  promo_id VARCHAR(50) NOT NULL,
  club_id VARCHAR(100) NOT NULL DEFAULT '0', -- '0' = all customers; non-'0' = club-only promotion
  description TEXT,
  ends_at TIMESTAMPTZ,
  last_seen_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (store_id, barcode, promo_id)
);

CREATE TABLE ingestion_files (
  id BIGSERIAL PRIMARY KEY,
  chain_id VARCHAR(20) NOT NULL REFERENCES chains(chain_id),
  file_name VARCHAR(255) NOT NULL,
  file_type VARCHAR(20) NOT NULL,         -- Stores / PriceFull / PromoFull (Price / Promo in v1.5)
  file_published_at TIMESTAMPTZ,          -- timestamp parsed from the file name or header
  file_hash CHAR(64) NOT NULL,
  status VARCHAR(20) NOT NULL,            -- RUNNING / SUCCESS / PARTIAL / FAILED
  rows_read INT DEFAULT 0,
  rows_loaded INT DEFAULT 0,
  rows_rejected INT DEFAULT 0,
  invalid_ean13_check_count INT DEFAULT 0,-- 13-digit barcodes kept with invalid EAN-13 check digit (Section 5.2)
  error_summary TEXT,
  processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (chain_id, file_name, file_hash)
);

-- Computed dynamically so per-unit prices never go stale after re-enrichment
CREATE VIEW v_current_prices AS
SELECT sp.store_id, sp.barcode, sp.price, sp.last_seen_at,
       p.category_slug, p.normalized_amount, p.normalized_unit, p.pack_count, p.size_conflict, p.classification_status,
       CASE WHEN p.normalized_amount > 0 AND p.normalized_unit IN ('g','ml')
            THEN sp.price / p.normalized_amount * 100 END AS price_per_100,
       CASE WHEN p.pack_count > 0 THEN sp.price / p.pack_count END AS price_per_unit
FROM store_prices sp JOIN products p USING (barcode)
WHERE sp.last_seen_at > NOW() - INTERVAL '7 days';  -- [to calibrate]
```

## 5. Data Pipeline (ETL)

### 5.1 Download & Ingestion

1. `Downloader` saves raw files to `raw/` and logs each file with its SHA-256 hash in `ingestion_files`. Previously ingested `(chain_id, file_name, file_hash)` tuples are skipped for full idempotency. Process `PriceFull` and `PromoFull` files **only** for `is_tracked = TRUE` stores (plus chain-level `Stores` files). Raw Phase 0 `samples/` (2+ GB) and `raw/` must be listed in `.gitignore`.
2. Stream-decompress `.gz`/`.zip`, auto-detect encoding (UTF-8, UTF-8 with BOM, `windows-1255`, UTF-16), and parse with `lxml.etree.iterparse(..., recover=True)` so malformed tags do not crash the entire file.
   - **Observed XML field names:** Price item timestamp tag is `<PriceUpdateTime>` (not `PriceUpdateDate`); manufacturer tags are `<ManufactureName>`, `<ManufactureCountry>`, and `<ManufactureItemDescription>`.
   - **`Stores` XML:** Match tag names case-insensitively (`SubChainID`/`SubChainId`, `ZIPCode`/`ZipCode`) and accept root `<Root>` or `<Chain>`. `<City>` is a numeric CBS code in 3 chains (`SHUFERSAL`, `RAMI_LEVY`, `OSHER_AD`), `'0'` in `YOHANANOF` (where 26 of 51 stores have `Address` `'unknown'`), and Hebrew names in `VICTORY_NEW_SOURCE`. Store coordinates and tracked-store membership come from `data/store_coordinates.csv`; for Shufersal's 11 sub-chains (including pharmacies), only sub-chains selected by the owner are tracked.
3. Failures are isolated per chain and per file and recorded in `ingestion_files.status`.
4. XML timestamps are naive local Israel time: explicitly convert from `Asia/Jerusalem` to UTC before storing.
5. **v1 `PriceFull`-only ingestion:** In v1, ingest **only** the latest `PriceFull` file per tracked store once a day at a scheduled time after every chain's morning publication (e.g. `15:00` local `[to calibrate]`). Set `chains.publish_cadence_hours = 24` for all chains in v1. Items missing from a `PriceFull` are not deleted; they age out via `last_seen_at`. `Price` (delta) ingestion moves to v1.5 behind a configuration flag `use_price_deltas=false` (Phase 0 findings: `VICTORY_NEW_SOURCE` hourly `Price` files are full-catalog dumps, `RAMI_LEVY` `Price` files re-emit ~900 items with almost no price changes, and `SHUFERSAL` keeps only one `Price` file per store). When `use_price_deltas=true` in v1.5, process files per store in `file_published_at` order and skip any delta older than the latest processed `PriceFull` of the same store.
6. **Promotions (`PromoFull` in v1, flag only):** Process `PromoFull` once a day for tracked stores only. Support both observed schemas: `Promotion/Groups/Group/PromotionItems/PromotionItem` (with `PromotionID`, `PromotionDescription`, `PromotionEndDateTime`, `ClubID`) and legacy `Promotion/PromotionItems/Item` (with `PromotionId`, `PromotionDescription`, `PromotionEndDate`/`PromotionEndHour`, `Clubs/ClubId`). Only promotions with `ClubID` `0` (all customers, e.g. `'0'` or `'0 - כלל הלקוחות'`) set the `"יש מבצע בסניף"` ("promo in store") badge; club-only promotions are stored with their `club_id` and shown only as a separate `"מבצע מועדון"` ("club promo") badge.

### 5.2 Normalization & Filtering

* **Store IDs:** Strip leading zeros consistently across `Stores` and price/promo files.
* **Barcodes:** Require digits only and `bIsWeighted == 0`:
  * Length `13`: keep (count separately in `invalid_ean13_check_count` if the EAN-13 check digit is invalid).
  * Length `10`–`12`: left-pad with zeros to `13` digits and keep **only** if the EAN-13 check digit is valid.
  * Length `8`: keep (EAN-8).
  * Everything else (shorter internal PLUs, non-digits, weighted items with `bIsWeighted != 0`, or 10–12 digit codes failing the EAN-13 check digit) is rejected and counted in `rows_rejected`.
  * **Canonical stored barcode:** `13` digits (`8` for EAN-8).
* **Prices:** Reject `price <= 0` during staging-to-target transfer and count in `rows_rejected`; keep `CHECK (price > 0)` as a database-level safety net.
* **Upsert flow:** `COPY` into an unconstrained temporary table, filter invalid rows, then `INSERT ... ON CONFLICT DO UPDATE`. Every processed file refreshes `last_seen_at` for present items. Any actual price change appends a row to `price_history`.
* **Cross-chain canonical product name:** Store per-chain raw values in `product_name_observations`. Select `products.display_name` by majority vote across chains, preferring names from chains that do not truncate `<ItemName>` at 20 characters (`SHUFERSAL`, `VICTORY_NEW_SOURCE`), and breaking remaining ties by longest string.
* **Missing/delisted items:** Items not seen in a store's files for over 7 days `[to calibrate]` are excluded via `v_current_prices` without hard deletion.

### 5.3 Package Size Extraction (Deterministic First)

Definitions:

- `normalized_amount` is the **total net content of the whole package** in the base unit (e.g., a 4x140g multipack has `normalized_amount = 560`, `normalized_unit = 'g'`).
- `pack_count` is the number of consumer units in the package (a 4-pack = 4; a dozen eggs = 12; a single item = 1). For products measured in `unit`, `normalized_amount` equals `pack_count`.

Per-observation extraction rules:

1. Structured XML fields: use `UnitQty`, falling back to `UnitOfMeasure` when `UnitQty` is `'לא ידוע'` (or empty), when units map unambiguously to `g`, `kg`, `ml`, `L`, or `unit`. When `UnitQty` is `'יחידות'` and `Quantity` is `0`, use `pack_count = 1` (`normalized_amount = 1`, `normalized_unit = 'unit'`).
2. Regex extraction from product name (e.g., `4X140ג`, `500 גרם`, `1.5 ל׳`), capturing `pack_count` for multipacks. **Still run the name regex on `unit`-resolved items** so explicit weights/volumes or multipack counts stated in the product name refine a generic `1 יחידות` XML value.
3. **Product-level cross-chain resolution:** Resolve `products.normalized_amount`, `normalized_unit`, and `pack_count` by majority vote across chain observations, preferring `g`/`ml` over `unit`. If chains report contradictory `g`/`ml` sizes (or incompatible non-`unit` units) with no majority, mark the product `size_conflict = TRUE` and exclude it from category ranking.
4. If unparseable: set `normalized_amount = NULL`, `size_source = 'NONE'`. The item still participates in exact-barcode comparisons but is excluded from category selection. Never ask an LLM to guess an unstated weight.

Convert all parsed sizes to base units (`g`, `ml`, `unit`).

### 5.4 Background LLM Classification (for `PENDING` products)

* Input: canonical name, manufacturer, and parsed size. Required structured JSON output: `brand`, `category_slug` from the closed taxonomy of 30-50 categories (or `other`), `attributes`, `confidence_score`.
* Extract `attributes` (e.g., fat percentage, flavor, sugar-free) **only** when explicitly stated in the product name; otherwise `null`. Never infer or hallucinate nutritional values.
* Process in batches of 50; persist by `(barcode, enrichment_version)` to avoid repeat charges.
* Mark `classification_status = 'NEEDS_REVIEW'` if `confidence_score < 0.75` `[to calibrate]`.
* Statistical outlier detection: flag `NEEDS_REVIEW` (and exclude from category cheapest-item selection) if `price_per_100` is below `0.33x` or above `3.0x` the category median.
* Manual review workflow: provide CLI commands `export-review` (exports `NEEDS_REVIEW` rows to CSV) and `import-review` (applies manual overrides).
* Start with 30-50 user-relevant categories and expand iteratively.

## 6. Search (v1: No Vectors)

* **`search_text` normalization:** Strip Hebrew geresh/gershayim/quotes (so `קוטג'` and `קוטג` match identically), hyphens, niqqud, and extra whitespace; lowercase Latin characters; append brand and Hebrew category name.
* **Query:** PostgreSQL `pg_trgm` `similarity()` on `search_text`, ordered by score, limited to 30 results. If the query matches a category name, prepend an "Add as category" card.
* **Performance target `[to calibrate]`:** P95 latency under 200ms on the v1 dataset.
* **v1.5:** Evaluate vector search only if measured search quality on real queries proves trigram search insufficient.

## 7. Basket Optimization

### Basket Items

* **`EXACT_BARCODE`:** Specific barcode and unit quantity.
* **`CATEGORY`:** `category_slug`, `target_amount`, `target_unit` (`g`, `ml`, or `unit`), and optional filters (`brands`, min/max size, or explicit `attributes` keys).

### Item Cost Calculation per Store

* **`EXACT_BARCODE`:** `store_price * quantity`.
* **`CATEGORY`:** Candidates are in-store products of the category that match the filters, have `classification_status != 'NEEDS_REVIEW'`, have `size_conflict = FALSE`, and are compatible with `target_unit`. The **selection key** and **pack count** depend on `target_unit`. Whole packages are always purchased, so no fractional-pack savings appear:

| `target_unit` | Compatible products | Selection key (lowest wins) | Packs to buy |
| --- | --- | --- | --- |
| `g` or `ml` | `normalized_unit` equals `target_unit` and `normalized_amount` is not null | `price_per_100` | `ceil(target_amount / normalized_amount)` |
| `unit` | `pack_count >= 1` | `price_per_unit` | `ceil(target_amount / pack_count)` |

  Item cost in the store = `packs * store_price` of the selected product. Products lacking the required size data (or flagged `size_conflict = TRUE`) participate only as `EXACT_BARCODE` items. The UI always shows the actual package size next to the selected product.

### Missing Items (Single Policy per Request)

Each request sets one `missing_policy`: `SUBSTITUTE` (default) or `STRICT`.

* **`STRICT`:** Only stores (or store pairs) covering 100% of the basket are ranked.
* **`SUBSTITUTE`:** If an `EXACT_BARCODE` item is missing in a store, select a deterministic substitute in that store: same `category_slug`, same `normalized_unit`, `size_conflict = FALSE`, package size within `+-25%` `[to calibrate]`, lowest `price_per_100` (or `price_per_unit` when the unit is `unit`). Flag it with `substituted: true`.
* An item-level `allow_substitute: false` can only **disable** substitution for that item; it never overrides a global `STRICT` policy.
* Items with no available substitute remain unpriced. Any store (or pair) with basket coverage below 70% `[to calibrate]` is excluded from the primary ranking and returned separately. Never assign zero cost or regional average prices to missing items.

### Multi-Store Splitting

* Candidate stores: all `is_tracked` stores within the requested radius (up to 60). Distance is straight-line (`ST_DWithin`), explicitly labeled as such in the UI.
* `K` is 1 or 2 in v1 (3 in v1.5). Total cost for store subset T: sum over items of the minimum item cost across the stores in T, plus `Penalty(T) = lambda * (|T| - 1)`, where `lambda` is `travel_penalty_nis` (default 15 NIS `[to calibrate]`).
* **Exact enumeration:** Fetch the `[stores x items]` cost matrix in a single SQL query and evaluate all single stores and 2-store pairs in NumPy.
* Recommend a split only if every store in the pair receives at least one item and `net_savings > 0` compared to the best single store.
* Response returns: best single store, best 2-store split, gross and net savings, per-store shopping lists, and item flags (`substituted`, `has_promo`, `has_club_promo`, `stale`).

## 8. REST API (under `/api/v1`)

| Endpoint | Description |
| --- | --- |
| `GET /stores/nearby?lat=&lng=&radius_km=` | Tracked stores within radius, sorted by distance, with `last_synced_at` |
| `GET /products/search?q=&limit=` | Normalized trigram search including matching categories |
| `GET /products/{barcode}/prices?lat=&lng=&radius_km=` | Prices across nearby stores with promo (`ClubID` 0 vs club-only) and staleness flags |
| `GET /categories` | List of canonical categories |
| `POST /basket/optimize` | Run basket optimization (see payload example below) |
| `GET /system/freshness` | Per-chain last successful run and percentage of fresh stores |

```json
{
  "location": { "lat": 32.0158, "lng": 34.7874, "radius_km": 5 },
  "constraints": {
    "max_stores": 2,
    "travel_penalty_nis": 15,
    "missing_policy": "SUBSTITUTE",
    "excluded_chain_ids": []
  },
  "items": [
    { "item_type": "EXACT_BARCODE", "barcode": "7290000066318", "quantity": 4, "allow_substitute": true },
    { "item_type": "CATEGORY", "category_slug": "dairy_protein_pudding", "target_amount": 6, "target_unit": "unit", "filters": { "brands": [] } }
  ]
}
```

Validate all payloads with Pydantic v2. For public deployment, add rate limiting on `POST /basket/optimize` (30 requests/minute per IP `[to calibrate]`).

## 9. User Interface (Hebrew RTL, Mobile-First)

* Hebrew UI with RTL layout by default, accessible contrast, comfortable touch targets, and full keyboard navigation.
* **Screen 1 - Location & Preferences:** Location comes from (a) the browser Geolocation API, or (b) a city/neighborhood chosen from a static list (`data/city_centroids.csv`, committed to the repo). No external geocoding service is called at runtime in v1. The UI works for any user-selected location, while v1 price data covers tracked stores in the Holon area. Also: radius (1-15 km, default 5), travel penalty, chain exclusions, and a freshness status line (`"X סניפים · עודכן לפני Y"`).
* **Screen 2 - Search & Basket:** Search products or categories, edit quantities, auto-save basket in `localStorage`, JSON export/import, and a `"טען סל לדוגמה"` (Load Sample Basket) demo button.
* **Screen 3 - Optimization Results:** Clear recommendation banner (e.g., `"עדיף לפצל: חיסכון נטו 27 ₪"` or `"לא שווה לפצל"`), single-store vs. split comparison, per-store shopping lists, and coverage percentage.
* **Item badges:** `"תחליף"` (substitute), `"יש מבצע בסניף"` (general promo flag, `ClubID` `0`), `"מבצע מועדון"` (separate club-only promo badge), `"נתון ישן"` (stale).
* **Screen 4 - Product Detail:** Prices by nearby store (history chart deferred to v1.5).
* **Persistent UI disclaimers:** Prices reflect chain-published in-store shelf prices (not delivery), club/membership promotions are excluded from price calculations (shown only as an informational badge), stock availability is not guaranteed, and distances are straight-line.

## 10. Quality, Freshness & Testing

* **Freshness thresholds:** A chain (`publish_cadence_hours = 24` in v1) is flagged stale if it has no successful run for more than 48 hours on weekdays, or more than 72 hours across Shabbat/holidays `[to calibrate]`. Items unseen for more than 7 days are hidden from results.
* **Parser tests:** Small trimmed real XML fixtures in `tests/fixtures/` (`samples/` is excluded via `.gitignore`), covering UTF-8 BOM, UTF-16, `windows-1255`, case-insensitive `Stores` tags and `<Root>`/`<Chain>` roots, both `PromoFull` schemas, malformed tags, and missing fields.
* **Optimizer tests:** Deterministic synthetic matrices verifying: no split when savings are below the penalty, no empty store in a split, `STRICT` vs. `SUBSTITUTE`, whole-package `ceil` calculation for both weight targets and unit targets (including that the selection key switches between `price_per_100` and `price_per_unit`), `size_conflict` exclusion from category ranking, and low-coverage store exclusion.
* **Evaluation set:** Manually labeled CSV of 100-200 products to benchmark classification and size accuracy after any prompt or model change. **Deterministic size extraction coverage is not accuracy**; accuracy is measured strictly against the labeled evaluation set.
* **Success metrics `[to calibrate]`:**
  * Deterministic size extraction coverage (A4): reported as a percentage (informational coverage metric, not accuracy).
  * Size extraction accuracy on parseable items (measured on the labeled evaluation set): `>= 98%`.
  * Category classification accuracy on the evaluation set: `>= 90%`.
  * Cross-chain comparability & basket coverage (A3):
    * (a) Per-chain share of barcodes present in at least 2 other chains (reported per chain as in `PHASE0_REPORT.md`).
    * (b) Basket coverage test on the owner's real shopping list `data/owner_basket.csv`, reported separately for (i) packaged items — target `>= 70%` found in at least 2 chains `[to calibrate]` — and (ii) loose/weighted items (produce, meat), which are reported only (out of v1 scope because they have chain-internal codes) so the owner can decide whether to bring them forward.
  * Zero duplicate rows on repeated ingestion of identical files.

## 11. Legal, Privacy & Geocoding

* **Attribution & Disclaimer:** Clearly state that price data is published by retailers under Israel's price-transparency requirements. This spec is not legal advice; review before wide public launch.
* **Privacy:** User coordinates are used only in memory for request calculation and are never persisted or written to logs. Baskets are stored client-side only (`localStorage`).
* **Store geocoding:** Abstracted behind a swappable `Geocoder` interface. In v1, tracked store coordinates are loaded once from `data/store_coordinates.csv` (`chain_id, sub_chain_id, store_code, lat, lng, source`), persisted with `coord_source`. Tracked stores (`is_tracked = TRUE`) are strictly the stores whose coordinates exist in `data/store_coordinates.csv` (covering the Holon area in v1). Google Maps Platform terms restrict long-term caching of coordinates and use with non-Google maps, so prefer a source whose license permits storage (e.g., OpenStreetMap under ODbL with attribution, or GovMap after verifying its terms). Provider choice and terms compliance remain the project owner's responsibility.
* **Runtime user location:** No external geocoding in v1 (see Section 9). Free-text address search is a v1.5 item and needs its own provider decision.

## 12. Milestones & Acceptance Criteria

| Milestone | Status | Scope | Acceptance Criteria |
| --- | --- | --- | --- |
| **M0: Phase 0 (~2 hours)** | Completed (`2026-11-30`) | Local download of `Stores`, `PriceFull` (3+ stores per chain), `Price` (delta, capped) and `PromoFull`/`Promo` from candidate chains into `samples/`, plus analysis script | `PHASE0_REPORT.md` answers A1-A9 with real numbers and recommends 3-4 chains |
| **M1: Vertical Slice (1 chain)** | Completed (`2026-11-30`) | Docker Compose, Alembic migrations, download/parse/load for 1 chain (`RAMI_LEVY`, tracked Holon stores), `<ItemStatus>` value-count inspection across chains, search and price API, minimal UI page | Re-running ingestion creates zero duplicates; `ingestion_files` populated; searching `"חלב"` returns per-store prices; `<ItemStatus>` value counts per chain inspected and reported |
| **M2: All v1 Chains** | Completed (`2026-12-07`) | Remaining chains, store coordinates CSV, daily `PromoFull` flags (`ClubID` 0 vs club-only), freshness tracking, stale-chain warning, `data/owner_basket.csv` coverage report | `>= 95%` of files ingest cleanly; every tracked store has valid coordinates |
| **M3: Size & Categories** | Completed (`2026-12-31`) | Deterministic size parser (`UnitQty` + `UnitOfMeasure` fallback, name regex on `unit` items, majority vote & `size_conflict`), LLM classifier worker, statistical outlier detection, review CLI | Section 10 accuracy/coverage metrics reported and meet targets (or gaps explained) |
| **M4: Basket Optimizer** | Completed (`2026-12-31`) | Optimization engine and `POST /basket/optimize` | All Section 10 optimizer tests pass; P95 latency `< 300ms` for a 40-item basket `[to calibrate]` |
| **M5: UI, Deployment & README** | Pending | Complete React PWA, location selection, sample basket, single-server deployment in Israel, architectural README | Live over HTTPS, works cleanly on mobile, displays all required disclaimers |

### v1.5 (Portfolio Layer, after M0-M5 complete)

`Price` (delta) ingestion behind `use_price_deltas=false` (with delta ordering/staleness tests), barcode scanner (ZXing or `BarcodeDetector` polyfill), price history charts, 3-store split, free-text address search, observability dashboard, documented evaluation reports, and a search quality audit before considering vector search.

## 13. Open Decisions (with Defaults)

| Decision | Default |
| --- | --- |
| Final 3-4 chains and area | Holon area (`data/store_coordinates.csv`); owner shops at Rami Levy and Yohananof in Holon, plus remaining v1 chains from M0 `PHASE0_REPORT.md` |
| `<ItemStatus>` filtering | Inspected and reported in M1 before deciding whether inactive items must be excluded |
| Store geocoding source | One-time `data/store_coordinates.csv` from a permissive source |
| LLM provider and model | Configured in `.env`, never hardcoded |
| Hosting | Local in v1; single Israeli VPS for the M5 live demo (verify current pricing before provisioning) |
