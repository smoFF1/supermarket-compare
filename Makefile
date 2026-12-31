PYTHON := .venv/bin/python
ALEMBIC := .venv/bin/alembic
DOCKER := /usr/bin/docker
API_URL ?= http://127.0.0.1:8000

.PHONY: test test-target db-check check up rebuild sync smoke status
.NOTPARALLEL: check

test:
	$(PYTHON) -m pytest

test-target:
	@test -n "$(FILE)" || (echo "Usage: make test-target FILE=tests/test_<name>.py" >&2; exit 2)
	$(PYTHON) -m pytest "$(FILE)"

db-check:
	$(ALEMBIC) upgrade head
	$(ALEMBIC) check

check: db-check test

up:
	$(DOCKER) compose up -d

rebuild:
	$(DOCKER) compose up -d --build

sync:
	$(DOCKER) compose exec -T worker python -m app.etl.cli run-daily

smoke:
	@$(PYTHON) -c 'import json, sys, urllib.parse, urllib.request; base = "$(API_URL)".rstrip("/"); q = urllib.parse.quote("חלב"); checks = [("/api/v1/stores/nearby?lat=32.0158&lng=34.7874", lambda d: isinstance(d, list)), ("/api/v1/categories", lambda d: isinstance(d, list) and len(d) > 0), (f"/api/v1/products/search?q={q}", lambda d: isinstance(d, dict) and "products" in d), ("/api/v1/system/freshness", lambda d: isinstance(d, dict) and "total_tracked_stores" in d)]; out = {}; [out.setdefault(p.split("?")[0], len(d) if isinstance(d, list) else True) for p, ok in checks for resp in [urllib.request.urlopen(base + p, timeout=10)] for d in [json.loads(resp.read().decode("utf-8"))] if (resp.status == 200 and ok(d)) or sys.exit(f"SMOKE FAILED: {p}")]; print(json.dumps({"smoke": "ok", "checked": out}, ensure_ascii=False))'

status:
	@$(PYTHON) -c 'import json; from app.db import get_psycopg_conn; conn = get_psycopg_conn(); cur = conn.cursor(); cur.execute("SELECT COUNT(*) FROM stores WHERE is_tracked = TRUE;"); tracked = int(cur.fetchone()[0]); cur.execute("SELECT COUNT(*) FROM products;"); prods = int(cur.fetchone()[0]); cur.execute("SELECT COUNT(DISTINCT v.barcode) FROM v_current_prices v JOIN stores s ON s.id = v.store_id JOIN chains c ON c.chain_id = s.chain_id WHERE s.is_tracked = TRUE AND c.is_active = TRUE;"); active = int(cur.fetchone()[0]); cur.execute("SELECT classification_status, COUNT(*) FROM products GROUP BY 1 ORDER BY 1;"); cls = {str(r[0]): int(r[1]) for r in cur.fetchall()}; cur.execute("SELECT COUNT(*) FROM products p WHERE p.classification_status = '\''PENDING'\'' AND EXISTS (SELECT 1 FROM v_current_prices v JOIN stores s ON s.id = v.store_id JOIN chains c ON c.chain_id = s.chain_id WHERE v.barcode = p.barcode AND s.is_tracked = TRUE AND c.is_active = TRUE);"); pend_act = int(cur.fetchone()[0]); conn.close(); print(json.dumps({"tracked_stores": tracked, "products": prods, "active_barcodes": active, "classification_status": cls, "pending_active": pend_act}, ensure_ascii=False))'
