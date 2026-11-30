from __future__ import annotations

import csv
import datetime as dt
import hashlib
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import psycopg

from app.etl.normalize import (
    CHAINS_REGISTRY,
    normalize_search_text,
    normalize_store_code,
    parse_filename_published_at,
    resolve_product_canonical,
)
from app.etl.parser import (
    load_cbs_localities,
    parse_price_full_xml,
    parse_stores_xml,
)


@dataclass
class IngestionOutcome:
    chain_id: str
    file_name: str
    file_type: str
    status: str  # SKIPPED_DUPLICATE / SKIPPED_UNTRACKED_STORE / SUCCESS / FAILED
    rows_read: int = 0
    rows_loaded: int = 0
    rows_rejected: int = 0
    invalid_ean13_check_count: int = 0
    price_changes_logged: int = 0
    error_summary: str | None = None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_chain(conn: psycopg.Connection, scraper_key: str) -> str:
    meta = CHAINS_REGISTRY[scraper_key]
    chain_id = str(meta["chain_id"])
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO chains (chain_id, name_he, scraper_key, publish_cadence_hours, is_active)
            VALUES (%s, %s, %s, %s, TRUE)
            ON CONFLICT (chain_id) DO UPDATE
              SET name_he = EXCLUDED.name_he,
                  scraper_key = EXCLUDED.scraper_key,
                  publish_cadence_hours = EXCLUDED.publish_cadence_hours,
                  is_active = TRUE;
            """,
            (chain_id, meta["name_he"], meta["scraper_key"], meta["publish_cadence_hours"]),
        )
    conn.commit()
    return chain_id


def load_store_coordinates_csv(csv_path: Path) -> dict[tuple[str, str, str], tuple[float, float, str]]:
    if not csv_path.exists():
        return {}
    coords: dict[tuple[str, str, str], tuple[float, float, str]] = {}
    with csv_path.open("r", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            chain_id = (row.get("chain_id") or "").strip()
            sub_id = normalize_store_code(row.get("sub_chain_id") or "1")
            store_code = normalize_store_code(row.get("store_code") or "")
            if not chain_id or not store_code:
                continue
            lat = float(row["lat"])
            lng = float(row["lng"])
            source = (row.get("source") or "manual").strip()[:30]
            coords[(chain_id, sub_id, store_code)] = (lat, lng, source)
    return coords


def sync_store_coordinates(conn: psycopg.Connection, coordinates_csv: Path) -> int:
    """Apply data/store_coordinates.csv: strictly stores in this CSV get is_tracked = TRUE."""
    coords = load_store_coordinates_csv(coordinates_csv)
    updated = 0
    with conn.cursor() as cur:
        # Reset is_tracked so CSV remains the single source of truth
        cur.execute("UPDATE stores SET is_tracked = FALSE;")
        for (chain_id, sub_id, store_code), (lat, lng, source) in coords.items():
            cur.execute(
                """
                UPDATE stores
                   SET location = ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography,
                       coord_source = %s,
                       is_tracked = TRUE
                 WHERE chain_id = %s AND sub_chain_id = %s AND store_code = %s;
                """,
                (lng, lat, source, chain_id, sub_id, store_code),
            )
            updated += cur.rowcount
    conn.commit()
    return updated


def _already_ingested(conn: psycopg.Connection, chain_id: str, file_name: str, file_hash: str) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT 1 FROM ingestion_files
             WHERE chain_id = %s AND file_name = %s AND file_hash = %s AND status = 'SUCCESS';
            """,
            (chain_id, file_name, file_hash),
        )
        return cur.fetchone() is not None


def ingest_stores_file(
    conn: psycopg.Connection,
    file_path: Path,
    chain_id: str,
    cbs_csv: Path | None = None,
    coordinates_csv: Path | None = None,
) -> IngestionOutcome:
    file_name = file_path.name
    file_hash = sha256_file(file_path)
    if _already_ingested(conn, chain_id, file_name, file_hash):
        if coordinates_csv:
            sync_store_coordinates(conn, coordinates_csv)
        return IngestionOutcome(chain_id, file_name, "Stores", "SKIPPED_DUPLICATE")

    cbs_map = load_cbs_localities(cbs_csv)
    published_at = parse_filename_published_at(file_name)
    try:
        records = parse_stores_xml(file_path, cbs_map=cbs_map, fallback_chain_id=chain_id)
        with conn.cursor() as cur:
            for st in records:
                cid = st.chain_id or chain_id
                cur.execute(
                    """
                    INSERT INTO stores (chain_id, sub_chain_id, store_code, name, address_raw, city, is_tracked)
                    VALUES (%s, %s, %s, %s, %s, %s, FALSE)
                    ON CONFLICT (chain_id, sub_chain_id, store_code) DO UPDATE
                      SET name = EXCLUDED.name,
                          address_raw = EXCLUDED.address_raw,
                          city = COALESCE(EXCLUDED.city, stores.city);
                    """,
                    (cid, st.sub_chain_id, st.store_code, st.name[:150], st.address_raw, st.city),
                )
            cur.execute(
                """
                INSERT INTO ingestion_files
                  (chain_id, file_name, file_type, file_published_at, file_hash, status,
                   rows_read, rows_loaded, rows_rejected, invalid_ean13_check_count)
                VALUES (%s, %s, 'Stores', %s, %s, 'SUCCESS', %s, %s, 0, 0)
                ON CONFLICT (chain_id, file_name, file_hash) DO UPDATE
                  SET status = 'SUCCESS',
                      rows_read = EXCLUDED.rows_read,
                      rows_loaded = EXCLUDED.rows_loaded,
                      processed_at = NOW();
                """,
                (chain_id, file_name, published_at, file_hash, len(records), len(records)),
            )
        conn.commit()
        if coordinates_csv:
            sync_store_coordinates(conn, coordinates_csv)
        return IngestionOutcome(
            chain_id=chain_id,
            file_name=file_name,
            file_type="Stores",
            status="SUCCESS",
            rows_read=len(records),
            rows_loaded=len(records),
        )
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        err = f"{type(exc).__name__}: {exc}"
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ingestion_files
                  (chain_id, file_name, file_type, file_published_at, file_hash, status, error_summary)
                VALUES (%s, %s, 'Stores', %s, %s, 'FAILED', %s)
                ON CONFLICT (chain_id, file_name, file_hash) DO UPDATE
                  SET status = 'FAILED', error_summary = EXCLUDED.error_summary, processed_at = NOW();
                """,
                (chain_id, file_name, published_at, file_hash, err[:1000]),
            )
        conn.commit()
        return IngestionOutcome(chain_id, file_name, "Stores", "FAILED", error_summary=err)


_FNAME_STORE_RE = re.compile(r"^[A-Za-z]+(\d{13})-(\d+)-(\d+)-")


def ingest_price_full_file(
    conn: psycopg.Connection,
    file_path: Path,
    chain_id: str,
) -> IngestionOutcome:
    """Ingest a PriceFull XML file for a tracked store using bulk COPY into a staging temp table."""
    file_name = file_path.name
    file_hash = sha256_file(file_path)
    if _already_ingested(conn, chain_id, file_name, file_hash):
        return IngestionOutcome(chain_id, file_name, "PriceFull", "SKIPPED_DUPLICATE")

    published_at = parse_filename_published_at(file_name)
    seen_at = dt.datetime.now(dt.timezone.utc)

    # Pre-extract store hint from filename if standard format
    fb_sub, fb_store = "1", "0"
    m_fn = _FNAME_STORE_RE.match(file_name)
    if m_fn:
        fb_sub = normalize_store_code(m_fn.group(2))
        fb_store = normalize_store_code(m_fn.group(3))

    try:
        parsed = parse_price_full_xml(
            file_path,
            fallback_chain_id=chain_id,
            fallback_sub_chain_id=fb_sub,
            fallback_store_code=fb_store,
        )
        effective_chain = parsed.chain_id or chain_id

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, is_tracked FROM stores
                 WHERE chain_id = %s AND sub_chain_id = %s AND store_code = %s;
                """,
                (effective_chain, parsed.sub_chain_id, parsed.store_code),
            )
            row = cur.fetchone()
            if row is None or not row[1]:
                return IngestionOutcome(
                    chain_id=effective_chain,
                    file_name=file_name,
                    file_type="PriceFull",
                    status="SKIPPED_UNTRACKED_STORE",
                    rows_read=parsed.rows_read,
                )
            store_id = int(row[0])

            # Bulk COPY into unconstrained temporary staging table (SPEC Section 3 & 5.2)
            cur.execute(
                """
                CREATE TEMP TABLE tmp_price_stage (
                  barcode VARCHAR(20) NOT NULL,
                  raw_name VARCHAR(255) NOT NULL,
                  manufacturer VARCHAR(150),
                  search_text TEXT NOT NULL,
                  price NUMERIC(10,2) NOT NULL,
                  price_updated_at TIMESTAMPTZ,
                  quantity NUMERIC(10,3),
                  unit_qty VARCHAR(50),
                  unit_of_measure VARCHAR(50),
                  normalized_amount NUMERIC(10,2),
                  normalized_unit VARCHAR(10),
                  pack_count INT NOT NULL,
                  size_source VARCHAR(20) NOT NULL
                ) ON COMMIT DROP;
                """
            )
            with cur.copy(
                """
                COPY tmp_price_stage (
                  barcode, raw_name, manufacturer, search_text, price, price_updated_at,
                  quantity, unit_qty, unit_of_measure, normalized_amount, normalized_unit,
                  pack_count, size_source
                ) FROM STDIN
                """
            ) as copy:
                for it in parsed.items.values():
                    stext = normalize_search_text(it.raw_name, it.manufacturer)
                    copy.write_row(
                        (
                            it.barcode,
                            it.raw_name,
                            it.manufacturer,
                            stext,
                            it.price,
                            it.price_updated_at,
                            it.quantity,
                            it.unit_qty,
                            it.unit_of_measure,
                            it.normalized_amount,
                            it.normalized_unit,
                            it.pack_count,
                            it.size_source,
                        )
                    )

            # 1. Seed new products (single-chain values initially; multi-chain canonical reconciled below)
            cur.execute(
                """
                INSERT INTO products (
                  barcode, display_name, search_text, manufacturer,
                  normalized_amount, normalized_unit, pack_count, size_source, updated_at
                )
                SELECT barcode, raw_name, search_text, manufacturer,
                       normalized_amount, normalized_unit, pack_count, size_source, %s
                  FROM tmp_price_stage
                ON CONFLICT (barcode) DO UPDATE
                  SET manufacturer = COALESCE(products.manufacturer, EXCLUDED.manufacturer),
                      updated_at = EXCLUDED.updated_at;
                """,
                (seen_at,),
            )

            # 2. Upsert per-chain raw observations
            cur.execute(
                """
                INSERT INTO product_name_observations (
                  chain_id, barcode, raw_name, quantity, unit_of_measure, unit_qty, last_seen_at
                )
                SELECT %s, barcode, raw_name, quantity, unit_of_measure, unit_qty, %s
                  FROM tmp_price_stage
                ON CONFLICT (chain_id, barcode) DO UPDATE
                  SET raw_name = EXCLUDED.raw_name,
                      quantity = EXCLUDED.quantity,
                      unit_of_measure = EXCLUDED.unit_of_measure,
                      unit_qty = EXCLUDED.unit_qty,
                      last_seen_at = EXCLUDED.last_seen_at;
                """,
                (effective_chain, seen_at),
            )

            # 3. Reconcile canonical display_name, size, size_conflict, and search_text for products
            #    that have observations in >= 2 chains (or refresh single-chain product from stage)
            cur.execute(
                """
                UPDATE products p
                   SET display_name = s.raw_name,
                       search_text = s.search_text,
                       normalized_amount = s.normalized_amount,
                       normalized_unit = s.normalized_unit,
                       pack_count = s.pack_count,
                       size_source = s.size_source,
                       size_conflict = FALSE
                  FROM tmp_price_stage s
                 WHERE p.barcode = s.barcode
                   AND (SELECT COUNT(*) FROM product_name_observations o WHERE o.barcode = p.barcode) = 1;
                """
            )
            cur.execute(
                """
                SELECT o.barcode, o.chain_id, o.raw_name, o.quantity, o.unit_of_measure, o.unit_qty,
                       p.manufacturer, p.brand, c.name_he
                  FROM product_name_observations o
                  JOIN products p ON p.barcode = o.barcode
                  LEFT JOIN categories c ON c.slug = p.category_slug
                 WHERE o.barcode IN (
                   SELECT s.barcode FROM tmp_price_stage s
                    WHERE (SELECT COUNT(*) FROM product_name_observations o2 WHERE o2.barcode = s.barcode) > 1
                 );
                """
            )
            multi_obs: dict[str, list[dict[str, object]]] = {}
            prod_extra: dict[str, tuple[str | None, str | None, str | None]] = {}
            for bc, cid, rname, qty, uom, uq, mfg, brd, cat_he in cur.fetchall():
                multi_obs.setdefault(bc, []).append(
                    {
                        "chain_id": cid,
                        "raw_name": rname,
                        "quantity": Decimal(str(qty)) if qty is not None else None,
                        "unit_of_measure": uom,
                        "unit_qty": uq,
                    }
                )
                prod_extra[bc] = (mfg, brd, cat_he)
            for bc, obs_list in multi_obs.items():
                resolved = resolve_product_canonical(obs_list)
                mfg, brd, cat_he = prod_extra[bc]
                dname = str(resolved["display_name"] or bc)[:255]
                stext = normalize_search_text(dname, mfg, brd, cat_he)
                cur.execute(
                    """
                    UPDATE products
                       SET display_name = %s,
                           search_text = %s,
                           normalized_amount = %s,
                           normalized_unit = %s,
                           pack_count = %s,
                           size_source = %s,
                           size_conflict = %s,
                           updated_at = %s
                     WHERE barcode = %s;
                    """,
                    (
                        dname,
                        stext,
                        resolved["normalized_amount"],
                        resolved["normalized_unit"],
                        resolved["pack_count"],
                        resolved["size_source"],
                        resolved["size_conflict"],
                        seen_at,
                        bc,
                    ),
                )

            # 4. Append price_history ONLY when actual price changed (SPEC Section 5.2)
            cur.execute(
                """
                INSERT INTO price_history (store_id, barcode, old_price, new_price, valid_from)
                SELECT %s, s.barcode, sp.price, s.price, COALESCE(s.price_updated_at, %s)
                  FROM tmp_price_stage s
                  JOIN store_prices sp ON sp.store_id = %s AND sp.barcode = s.barcode
                 WHERE sp.price <> s.price;
                """,
                (store_id, published_at, store_id),
            )
            price_changes = cur.rowcount

            # 5. Upsert store_prices & refresh last_seen_at
            cur.execute(
                """
                INSERT INTO store_prices (store_id, barcode, price, price_updated_at, last_seen_at)
                SELECT %s, barcode, price, price_updated_at, %s
                  FROM tmp_price_stage
                ON CONFLICT (store_id, barcode) DO UPDATE
                  SET price = EXCLUDED.price,
                      price_updated_at = EXCLUDED.price_updated_at,
                      last_seen_at = EXCLUDED.last_seen_at;
                """,
                (store_id, seen_at),
            )

            # 6. Refresh store last_synced_at & log ingestion_files
            cur.execute("UPDATE stores SET last_synced_at = %s WHERE id = %s;", (seen_at, store_id))
            cur.execute(
                """
                INSERT INTO ingestion_files
                  (chain_id, file_name, file_type, file_published_at, file_hash, status,
                   rows_read, rows_loaded, rows_rejected, invalid_ean13_check_count)
                VALUES (%s, %s, 'PriceFull', %s, %s, 'SUCCESS', %s, %s, %s, %s)
                ON CONFLICT (chain_id, file_name, file_hash) DO UPDATE
                  SET status = 'SUCCESS',
                      rows_read = EXCLUDED.rows_read,
                      rows_loaded = EXCLUDED.rows_loaded,
                      rows_rejected = EXCLUDED.rows_rejected,
                      invalid_ean13_check_count = EXCLUDED.invalid_ean13_check_count,
                      processed_at = NOW();
                """,
                (
                    effective_chain,
                    file_name,
                    published_at,
                    file_hash,
                    parsed.rows_read,
                    parsed.rows_loaded,
                    parsed.rows_rejected,
                    parsed.invalid_ean13_check_count,
                ),
            )
        conn.commit()
        return IngestionOutcome(
            chain_id=effective_chain,
            file_name=file_name,
            file_type="PriceFull",
            status="SUCCESS",
            rows_read=parsed.rows_read,
            rows_loaded=parsed.rows_loaded,
            rows_rejected=parsed.rows_rejected,
            invalid_ean13_check_count=parsed.invalid_ean13_check_count,
            price_changes_logged=price_changes,
        )
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        err = f"{type(exc).__name__}: {exc}"
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ingestion_files
                  (chain_id, file_name, file_type, file_published_at, file_hash, status, error_summary)
                VALUES (%s, %s, 'PriceFull', %s, %s, 'FAILED', %s)
                ON CONFLICT (chain_id, file_name, file_hash) DO UPDATE
                  SET status = 'FAILED', error_summary = EXCLUDED.error_summary, processed_at = NOW();
                """,
                (chain_id, file_name, published_at, file_hash, err[:1000]),
            )
        conn.commit()
        return IngestionOutcome(chain_id, file_name, "PriceFull", "FAILED", error_summary=err)
