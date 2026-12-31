# AGENTS.md — Deterministic Dev & Token-Discipline Rules

## Environment Facts
- **Python / Alembic:** `.venv/bin/python`, `.venv/bin/alembic` (Python 3.12 virtualenv)
- **Make / Docker:** `/usr/bin/make`, `/usr/bin/docker` (`docker compose`)
- **Local Services (`docker-compose.yml`):** PostGIS 16 (`127.0.0.1:5432`), FastAPI (`127.0.0.1:8000`), React/Vite (`127.0.0.1:5173`), ETL Worker (`supermarket-worker`)
- **Canonical Spec:** `SPEC.md` (v2.3)

## Deterministic `Makefile` Targets
- `make test` — Run full offline `pytest` suite (`0` external network/LLM calls)
- `make test-target FILE=tests/test_<name>.py` — Run a single targeted test file during edits
- `make db-check` — Verify `alembic upgrade head` + `alembic check` (zero ORM drift)
- `make check` — Single pre-commit gate (`db-check` + `test`)
- `make up` / `make rebuild` — Start or rebuild Docker Compose services
- `make sync` — Run daily `PriceFull` + `PromoFull` ETL inside `supermarket-worker`
- `make smoke` — Deterministic HTTP smoke check across core `/api/v1/*` endpoints
- `make status` — One-line JSON summary of live PostgreSQL store, price, and M3 counts

## Strict Execution Rules
1. Never run bare `python`, `pytest`, or `alembic`; always use `.venv/bin/python` or `make` targets.
2. Read only files directly relevant to the current milestone — avoid broad exploratory scans.
3. While iterating on code, run ONLY `make test-target FILE=...`; run `make check` once before commit.
4. Never run live portal scraping (`make sync` / `run-daily`), `make rebuild`, or live LLM API calls unless explicitly asked by the user.
5. Never read/print `.env` secrets or hardcode LLM model names; mock all LLM calls in `pytest`.
6. Update `SPEC.md` **only once at the end of each completed milestone** (never mid-milestone): (a) append owner-approved deviations and calibrated `[to calibrate]` values to the top `Changelog`, and (b) mark completed milestones with status/date in Section 12.
   Never silently rewrite original `SPEC.md` requirements.
