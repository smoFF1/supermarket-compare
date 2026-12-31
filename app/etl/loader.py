from __future__ import annotations

import csv
import datetime as dt
import hashlib
import logging
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import psycopg

from app.etl.normalize import (
    CHAINS_REGISTRY,
    V1_ACTIVE_CHAINS,
    normalize_search_text,
    normalize_store_code,
    parse_filename_published_at,
    resolve_product_canonical,
    strip_promo_markers,
)
from app.etl.parser import (
    load_cbs_localities,
    parse_price_full_xml,
    parse_promo_full_xml,
    parse_stores_xml,
)

logger = logging.getLogger(__name__)

REQUIRED_COORDS_COLUMNS = {"chain_id", "sub_chain_id", "store_code", "lat", "lng"}
PRICE_RATIO_SUSPECT_THRESHOLD = Decimal("2.5")  # [to calibrate]


@dataclass
class IngestionOutcome:
    chain_id: str
    file_name: str
    file_type: str
    status: str  # SKIPPED_DUPLICATE / SKIPPED_UNTRACKED_STORE / SUCCESS / FAILED / MISSING_REMOTE_FILE
    rows_read: int = 0
    rows_loaded: int = 0
    rows_rejected: int = 0
    invalid_ean13_check_count: int = 0
    rejected_weighted_count: int = 0
    rejected_short_code_count: int = 0
    rejected_invalid_check_digit_count: int = 0
    rejected_nonpositive_price_count: int = 0
    xml_recover_errors: int = 0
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


def ensure_active_v1_chains(conn: psycopg.Connection) -> list[str]:
    """Ensure only the approved v1 chains are marked is_active = TRUE."""
    active_cids: list[str] = []
    for sk in V1_ACTIVE_CHAINS:
        active_cids.append(ensure_chain(conn, sk))
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE chains SET is_active = FALSE WHERE NOT (chain_id = ANY(%s));",
            (active_cids,),
        )
    conn.commit()
    return active_cids


def load_store_coordinates_csv(
    csv_path: Path,
) -> dict[tuple[str, str, str], tuple[float, float, str, str | None]]:
    """Validate and parse `store_coordinates.csv`. Raises on missing/empty/malformed CSV."""
    if not csv_path.is_file():
        raise FileNotFoundError(f"Store coordinates CSV does not exist: {csv_path}")

    coords: dict[tuple[str, str, str], tuple[float, float, str, str | None]] = {}
    with csv_path.open("r", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        headers = {h.strip() for h in (reader.fieldnames or []) if h}
        missing_cols = REQUIRED_COORDS_COLUMNS - headers
        if missing_cols:
            raise ValueError(
                f"Store coordinates CSV {csv_path} missing required columns: {sorted(missing_cols)}"
            )

        for idx, row in enumerate(reader, start=2):
            chain_id = (row.get("chain_id") or "").strip()
            sub_id = normalize_store_code(row.get("sub_chain_id") or "")
            store_code = normalize_store_code(row.get("store_code") or "")
            if not chain_id or not (row.get("store_code") or "").strip():
                raise ValueError(f"Invalid empty chain_id/store_code at {csv_path}:{idx}")
            try:
                lat = float(row["lat"])
                lng = float(row["lng"])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Invalid lat/lng at {csv_path}:{idx}: {exc}") from exc

            if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
                raise ValueError(f"Out-of-bounds coordinates ({lat}, {lng}) at {csv_path}:{idx}")

            source = (row.get("source") or "manual").strip()[:30]
            mq_raw = (row.get("match_quality") or "").strip()[:30]
            if mq_raw and mq_raw not in ("precise", "needs_manual_check"):
                raise ValueError(f"Invalid match_quality '{mq_raw}' at {csv_path}:{idx}")
            match_quality = mq_raw or None
            coords[(chain_id, sub_id, store_code)] = (lat, lng, source, match_quality)

    if not coords:
        raise ValueError(f"Store coordinates CSV {csv_path} contains zero store rows")
    return coords


def sync_store_coordinates(
    conn: psycopg.Connection,
    coordinates_csv: Path,
    strict_all_rows: bool = False,
) -> int:
    """Validate `store_coordinates.csv` up front, then atomically sync `is_tracked` and coordinates."""
    coords = load_store_coordinates_csv(coordinates_csv)
    csv_chains = sorted({cid for (cid, _, _) in coords})

    try:
        updated = 0
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM stores WHERE chain_id = ANY(%s);", (csv_chains,))
            existing_store_rows = int(cur.fetchone()[0])

            cur.execute("UPDATE stores SET is_tracked = FALSE;")
            unmatched: list[tuple[str, str, str]] = []
            for (chain_id, sub_id, store_code), (lat, lng, source, match_quality) in coords.items():
                cur.execute(
                    """
                    UPDATE stores
                       SET location = ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography,
                           coord_source = %s,
                           match_quality = %s,
                           is_tracked = TRUE
                     WHERE chain_id = %s AND sub_chain_id = %s AND store_code = %s;
                    """,
                    (lng, lat, source, match_quality, chain_id, sub_id, store_code),
                )
                matched = cur.rowcount
                if matched == 0:
                    cur.execute(
                        """
                        UPDATE stores
                           SET location = ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography,
                               coord_source = %s,
                               match_quality = %s,
                               is_tracked = TRUE
                         WHERE chain_id = %s AND store_code = %s
                           AND (SELECT COUNT(*) FROM stores s2 WHERE s2.chain_id = %s AND s2.store_code = %s) = 1;
                        """,
                        (lng, lat, source, match_quality, chain_id, store_code, chain_id, store_code),
                    )
                    matched = cur.rowcount
                if matched == 0:
                    unmatched.append((chain_id, sub_id, store_code))
                updated += matched

            if existing_store_rows > 0 and updated == 0:
                raise ValueError(
                    f"Zero stores matched {coordinates_csv} despite {existing_store_rows} stores in DB"
                )
            if strict_all_rows and unmatched:
                raise ValueError(f"Unmatched store_coordinates.csv rows: {unmatched[:10]}")

        conn.commit()
        if unmatched:
            sample = ", ".join(f"{cid}:{sub}:{sc}" for cid, sub, sc in unmatched[:10])
            extra = f" (+{len(unmatched) - 10} more)" if len(unmatched) > 10 else ""
            logger.warning(
                "sync_store_coordinates: %d/%d CSV store rows did not match any row in `stores` and remain untracked: %s%s",
                len(unmatched),
                len(coords),
                sample,
                extra,
            )
        return updated
    except Exception:
        conn.rollback()
        raise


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


def _resolve_tracked_store_id(
    cur: psycopg.Cursor,
    chain_id: str,
    sub_chain_id: str,
    store_code: str,
) -> int | None:
    """Resolve tracked store_id: primary match (chain_id, sub_chain_id, store_code),
    falling back to (chain_id, store_code) only when store_code is unique within chain_id."""
    cur.execute(
        """
        SELECT id, is_tracked FROM stores
         WHERE chain_id = %s AND sub_chain_id = %s AND store_code = %s;
        """,
        (chain_id, sub_chain_id, store_code),
    )
    row = cur.fetchone()
    if row is not None:
        return int(row[0]) if row[1] else None

    cur.execute(
        """
        SELECT id, is_tracked FROM stores
         WHERE chain_id = %s AND store_code = %s;
        """,
        (chain_id, store_code),
    )
    rows = cur.fetchall()
    if len(rows) == 1:
        return int(rows[0][0]) if rows[0][1] else None
    return None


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
        if not records:
            raise ValueError(f"Stores XML {file_name} yielded 0 store records")

        with conn.cursor() as cur:
            for st in records:
                cid = st.chain_id or chain_id
                cur.execute(
                    """
                    INSERT INTO stores (
                      chain_id, sub_chain_id, sub_chain_name, store_code, name, address_raw, city, is_tracked
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, FALSE)
                    ON CONFLICT (chain_id, sub_chain_id, store_code) DO UPDATE
                      SET sub_chain_name = COALESCE(EXCLUDED.sub_chain_name, stores.sub_chain_name),
                          name = EXCLUDED.name,
                          address_raw = EXCLUDED.address_raw,
                          city = COALESCE(EXCLUDED.city, stores.city);
                    """,
                    (
                        cid,
                        st.sub_chain_id,
                        st.sub_chain_name,
                        st.store_code,
                        st.name[:150],
                        st.address_raw,
                        st.city,
                    ),
                )
            cur.execute(
                """
                INSERT INTO ingestion_files
                  (chain_id, file_name, file_type, file_published_at, file_hash, status,
                   rows_read, rows_loaded, rows_rejected, invalid_ean13_check_count,
                   rejected_weighted_count, rejected_short_code_count,
                   rejected_invalid_check_digit_count, rejected_nonpositive_price_count,
                   xml_recover_errors)
                VALUES (%s, %s, 'Stores', %s, %s, 'SUCCESS', %s, %s, 0, 0, 0, 0, 0, 0, 0)
                ON CONFLICT (chain_id, file_name, file_hash) DO UPDATE
                  SET status = 'SUCCESS',
                      rows_read = EXCLUDED.rows_read,
                      rows_loaded = EXCLUDED.rows_loaded,
                      error_summary = NULL,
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
    ingested_at: dt.datetime | None = None,
) -> IngestionOutcome:
    """Ingest a PriceFull XML file for a tracked store using bulk COPY into a staging temp table."""
    file_name = file_path.name
    file_hash = sha256_file(file_path)
    if _already_ingested(conn, chain_id, file_name, file_hash):
        return IngestionOutcome(chain_id, file_name, "PriceFull", "SKIPPED_DUPLICATE")

    published_at = parse_filename_published_at(file_name)
    now_utc = ingested_at or dt.datetime.now(dt.timezone.utc)
    # M2.1: last_seen_at = LEAST(ingestion time, file_published_at); fall back to ingestion time if unparseable
    seen_at = min(now_utc, published_at) if published_at is not None else now_utc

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
            store_id = _resolve_tracked_store_id(
                cur, effective_chain, parsed.sub_chain_id, parsed.store_code
            )
            if store_id is None:
                return IngestionOutcome(
                    chain_id=effective_chain,
                    file_name=file_name,
                    file_type="PriceFull",
                    status="SKIPPED_UNTRACKED_STORE",
                    rows_read=parsed.rows_read,
                    rows_rejected=parsed.rows_rejected,
                    rejected_weighted_count=parsed.rejected_weighted_count,
                    rejected_short_code_count=parsed.rejected_short_code_count,
                    rejected_invalid_check_digit_count=parsed.rejected_invalid_check_digit_count,
                    rejected_nonpositive_price_count=parsed.rejected_nonpositive_price_count,
                    xml_recover_errors=parsed.recover_errors,
                )

            if parsed.rows_loaded == 0:
                raise ValueError(
                    f"PriceFull {file_name} yielded 0 valid items (read={parsed.rows_read}, recover_errors={parsed.recover_errors})"
                )

            cur.execute(
                """
                CREATE TEMP TABLE tmp_price_stage (
                  barcode VARCHAR(20) NOT NULL,
                  raw_name VARCHAR(255) NOT NULL,
                  clean_name VARCHAR(255) NOT NULL,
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
                  barcode, raw_name, clean_name, manufacturer, search_text, price, price_updated_at,
                  quantity, unit_qty, unit_of_measure, normalized_amount, normalized_unit,
                  pack_count, size_source
                ) FROM STDIN
                """
            ) as copy:
                for it in parsed.items.values():
                    cname = (strip_promo_markers(it.raw_name) or it.barcode)[:255]
                    stext = normalize_search_text(cname, it.manufacturer)
                    copy.write_row(
                        (
                            it.barcode,
                            it.raw_name,
                            cname,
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

            cur.execute(
                """
                CREATE TEMP TABLE tmp_obs_diff ON COMMIT DROP AS
                SELECT s.barcode
                  FROM tmp_price_stage s
                  LEFT JOIN product_name_observations o
                    ON o.chain_id = %s AND o.barcode = s.barcode
                 WHERE o.barcode IS NULL
                    OR (o.raw_name, o.quantity, o.unit_of_measure, o.unit_qty)
                       IS DISTINCT FROM (s.raw_name, s.quantity, s.unit_of_measure, s.unit_qty);
                """,
                (effective_chain,),
            )

            # 1. Seed new products (display_name uses promo-stripped clean_name; raw_name stays intact in observations)
            cur.execute(
                """
                INSERT INTO products (
                  barcode, display_name, search_text, manufacturer,
                  normalized_amount, normalized_unit, pack_count, size_source, updated_at
                )
                SELECT barcode, clean_name, search_text, manufacturer,
                       normalized_amount, normalized_unit, pack_count, size_source, %s
                  FROM tmp_price_stage
                ON CONFLICT (barcode) DO UPDATE
                  SET manufacturer = COALESCE(products.manufacturer, EXCLUDED.manufacturer),
                      updated_at = EXCLUDED.updated_at;
                """,
                (seen_at,),
            )

            # 2. Upsert per-chain raw observations (raw_name preserved verbatim)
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

            # 3. Reconcile canonical display_name, size, size_conflict, and search_text deterministically
            #    (preserving p.brand + categories.name_he in search_text and skipping MANUAL overrides)
            cur.execute(
                """
                SELECT o.barcode, o.chain_id, o.raw_name, o.quantity, o.unit_of_measure, o.unit_qty,
                       p.manufacturer, p.brand, c.name_he
                  FROM product_name_observations o
                  JOIN products p ON p.barcode = o.barcode
                  LEFT JOIN categories c ON c.slug = p.category_slug
                 WHERE o.barcode IN (SELECT d.barcode FROM tmp_obs_diff d)
                   AND p.classification_source <> 'MANUAL'
                 ORDER BY o.barcode ASC, o.chain_id ASC;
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

            if multi_obs:
                cur.execute(
                    """
                    CREATE TEMP TABLE tmp_resolved_products (
                      barcode VARCHAR(20) NOT NULL,
                      display_name VARCHAR(255) NOT NULL,
                      search_text TEXT NOT NULL,
                      normalized_amount NUMERIC(10,2),
                      normalized_unit VARCHAR(10),
                      pack_count INT NOT NULL,
                      size_source VARCHAR(20) NOT NULL,
                      size_conflict BOOLEAN NOT NULL
                    ) ON COMMIT DROP;
                    """
                )
                with cur.copy(
                    """
                    COPY tmp_resolved_products (
                      barcode, display_name, search_text, normalized_amount,
                      normalized_unit, pack_count, size_source, size_conflict
                    ) FROM STDIN
                    """
                ) as copy_res:
                    for bc, obs_list in multi_obs.items():
                        resolved = resolve_product_canonical(obs_list)
                        mfg, brd, cat_he = prod_extra[bc]
                        dname = str(resolved["display_name"] or bc)[:255]
                        stext = normalize_search_text(dname, mfg, brd, cat_he)
                        copy_res.write_row(
                            (
                                bc,
                                dname,
                                stext,
                                resolved["normalized_amount"],
                                resolved["normalized_unit"],
                                resolved["pack_count"],
                                resolved["size_source"],
                                resolved["size_conflict"],
                            )
                        )
                cur.execute(
                    """
                    UPDATE products p
                       SET display_name = r.display_name,
                           search_text = r.search_text,
                           normalized_amount = r.normalized_amount,
                           normalized_unit = r.normalized_unit,
                           pack_count = r.pack_count,
                           size_source = r.size_source,
                           size_conflict = r.size_conflict,
                           updated_at = %s
                      FROM tmp_resolved_products r
                    WHERE p.barcode = r.barcode
                      AND p.classification_source <> 'MANUAL';
                    """,
                    (seen_at,),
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

            # 5. Upsert store_prices & refresh last_seen_at (monotonic GREATEST so older re-runs never regress)
            cur.execute(
                """
                INSERT INTO store_prices (store_id, barcode, price, price_updated_at, last_seen_at)
                SELECT %s, barcode, price, price_updated_at, %s
                  FROM tmp_price_stage
                ON CONFLICT (store_id, barcode) DO UPDATE
                  SET price = EXCLUDED.price,
                      price_updated_at = EXCLUDED.price_updated_at,
                      last_seen_at = GREATEST(store_prices.last_seen_at, EXCLUDED.last_seen_at);
                """,
                (store_id, seen_at),
            )

            # 6. Recompute cross-chain price_ratio_suspect (max/min > 2.5 across >=2 active chains) for touched barcodes
            cur.execute(
                """
                UPDATE products p
                   SET price_ratio_suspect = COALESCE((
                         SELECT COUNT(DISTINCT s.chain_id) >= 2
                                AND (MAX(sp.price) / NULLIF(MIN(sp.price), 0)) > %s
                           FROM store_prices sp
                           JOIN stores s ON s.id = sp.store_id
                           JOIN chains c ON c.chain_id = s.chain_id
                          WHERE sp.barcode = p.barcode
                            AND s.is_tracked = TRUE
                            AND c.is_active = TRUE
                            AND sp.last_seen_at > %s - INTERVAL '7 days'
                       ), FALSE)
                  FROM (SELECT DISTINCT barcode FROM tmp_price_stage) stg
                 WHERE p.barcode = stg.barcode;
                """,
                (PRICE_RATIO_SUSPECT_THRESHOLD, now_utc),
            )

            # 7. Refresh store last_synced_at & last_file_published_at, then log ingestion_files
            cur.execute(
                """
                UPDATE stores
                   SET last_synced_at = %s,
                       last_file_published_at = GREATEST(COALESCE(last_file_published_at, %s), %s)
                 WHERE id = %s;
                """,
                (now_utc, seen_at, seen_at, store_id),
            )
            cur.execute(
                """
                INSERT INTO ingestion_files
                  (chain_id, file_name, file_type, file_published_at, file_hash, status,
                   rows_read, rows_loaded, rows_rejected, invalid_ean13_check_count,
                   rejected_weighted_count, rejected_short_code_count,
                   rejected_invalid_check_digit_count, rejected_nonpositive_price_count,
                   xml_recover_errors)
                VALUES (%s, %s, 'PriceFull', %s, %s, 'SUCCESS', %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (chain_id, file_name, file_hash) DO UPDATE
                  SET status = 'SUCCESS',
                      rows_read = EXCLUDED.rows_read,
                      rows_loaded = EXCLUDED.rows_loaded,
                      rows_rejected = EXCLUDED.rows_rejected,
                      invalid_ean13_check_count = EXCLUDED.invalid_ean13_check_count,
                      rejected_weighted_count = EXCLUDED.rejected_weighted_count,
                      rejected_short_code_count = EXCLUDED.rejected_short_code_count,
                      rejected_invalid_check_digit_count = EXCLUDED.rejected_invalid_check_digit_count,
                      rejected_nonpositive_price_count = EXCLUDED.rejected_nonpositive_price_count,
                      xml_recover_errors = EXCLUDED.xml_recover_errors,
                      error_summary = NULL,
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
                    parsed.rejected_weighted_count,
                    parsed.rejected_short_code_count,
                    parsed.rejected_invalid_check_digit_count,
                    parsed.rejected_nonpositive_price_count,
                    parsed.recover_errors,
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
            rejected_weighted_count=parsed.rejected_weighted_count,
            rejected_short_code_count=parsed.rejected_short_code_count,
            rejected_invalid_check_digit_count=parsed.rejected_invalid_check_digit_count,
            rejected_nonpositive_price_count=parsed.rejected_nonpositive_price_count,
            xml_recover_errors=parsed.recover_errors,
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


def ingest_promo_full_file(
    conn: psycopg.Connection,
    file_path: Path,
    chain_id: str,
) -> IngestionOutcome:
    """Ingest a PromoFull XML file for a tracked store with snapshot-wipe safety guards."""
    file_name = file_path.name
    file_hash = sha256_file(file_path)
    if _already_ingested(conn, chain_id, file_name, file_hash):
        return IngestionOutcome(chain_id, file_name, "PromoFull", "SKIPPED_DUPLICATE")

    published_at = parse_filename_published_at(file_name)
    seen_at = dt.datetime.now(dt.timezone.utc)

    fb_sub, fb_store = "1", "0"
    m_fn = _FNAME_STORE_RE.match(file_name)
    if m_fn:
        fb_sub = normalize_store_code(m_fn.group(2))
        fb_store = normalize_store_code(m_fn.group(3))

    try:
        parsed = parse_promo_full_xml(
            file_path,
            fallback_chain_id=chain_id,
            fallback_sub_chain_id=fb_sub,
            fallback_store_code=fb_store,
        )
        effective_chain = parsed.chain_id or chain_id

        with conn.cursor() as cur:
            store_id = _resolve_tracked_store_id(
                cur, effective_chain, parsed.sub_chain_id, parsed.store_code
            )
            if store_id is None:
                return IngestionOutcome(
                    chain_id=effective_chain,
                    file_name=file_name,
                    file_type="PromoFull",
                    status="SKIPPED_UNTRACKED_STORE",
                    rows_read=parsed.rows_read,
                    rows_rejected=parsed.rows_rejected,
                    rejected_weighted_count=parsed.rejected_weighted_count,
                    rejected_short_code_count=parsed.rejected_short_code_count,
                    rejected_invalid_check_digit_count=parsed.rejected_invalid_check_digit_count,
                    rejected_nonpositive_price_count=parsed.rejected_nonpositive_price_count,
                    xml_recover_errors=parsed.recover_errors,
                )

            cur.execute("SELECT COUNT(*) FROM store_promo_flags WHERE store_id = %s;", (store_id,))
            prev_count = int(cur.fetchone()[0])

            # Snapshot-wipe safety checks: refuse to delete existing promos on malformed/empty files
            if not parsed.has_promotions_root:
                raise ValueError(f"PromoFull {file_name} is missing a <Promotions> root section")
            if parsed.rows_loaded == 0 and prev_count > 0:
                raise ValueError(
                    f"Refusing to wipe {prev_count} existing promos with 0-item PromoFull {file_name}"
                )
            if parsed.recover_errors > 0 and prev_count >= 20 and parsed.rows_loaded < (prev_count * 0.5):
                raise ValueError(
                    f"Truncated/corrupt PromoFull {file_name} ({parsed.recover_errors} XML errors, "
                    f"loaded={parsed.rows_loaded} vs prior={prev_count}); refusing snapshot replacement"
                )

            cur.execute(
                """
                CREATE TEMP TABLE tmp_promo_stage (
                  barcode VARCHAR(20) NOT NULL,
                  promo_id VARCHAR(50) NOT NULL,
                  club_id VARCHAR(100) NOT NULL,
                  description TEXT,
                  ends_at TIMESTAMPTZ
                ) ON COMMIT DROP;
                """
            )
            with cur.copy(
                """
                COPY tmp_promo_stage (barcode, promo_id, club_id, description, ends_at)
                FROM STDIN
                """
            ) as copy:
                for pf in parsed.flags.values():
                    copy.write_row(
                        (pf.barcode, pf.promo_id, pf.club_id, pf.description, pf.ends_at)
                    )

            cur.execute(
                """
                DELETE FROM store_promo_flags spf
                 WHERE spf.store_id = %s
                   AND NOT EXISTS (
                     SELECT 1 FROM tmp_promo_stage t
                      WHERE t.barcode = spf.barcode AND t.promo_id = spf.promo_id
                   );
                """,
                (store_id,),
            )
            cur.execute(
                """
                INSERT INTO store_promo_flags (
                  store_id, barcode, promo_id, club_id, description, ends_at, last_seen_at
                )
                SELECT %s, barcode, promo_id, club_id, description, ends_at, %s
                  FROM tmp_promo_stage
                ON CONFLICT (store_id, barcode, promo_id) DO UPDATE
                  SET club_id = EXCLUDED.club_id,
                      description = EXCLUDED.description,
                      ends_at = EXCLUDED.ends_at,
                      last_seen_at = EXCLUDED.last_seen_at;
                """,
                (store_id, seen_at),
            )

            cur.execute(
                """
                INSERT INTO ingestion_files
                  (chain_id, file_name, file_type, file_published_at, file_hash, status,
                   rows_read, rows_loaded, rows_rejected, invalid_ean13_check_count,
                   rejected_weighted_count, rejected_short_code_count,
                   rejected_invalid_check_digit_count, rejected_nonpositive_price_count,
                   xml_recover_errors)
                VALUES (%s, %s, 'PromoFull', %s, %s, 'SUCCESS', %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (chain_id, file_name, file_hash) DO UPDATE
                  SET status = 'SUCCESS',
                      rows_read = EXCLUDED.rows_read,
                      rows_loaded = EXCLUDED.rows_loaded,
                      rows_rejected = EXCLUDED.rows_rejected,
                      invalid_ean13_check_count = EXCLUDED.invalid_ean13_check_count,
                      rejected_weighted_count = EXCLUDED.rejected_weighted_count,
                      rejected_short_code_count = EXCLUDED.rejected_short_code_count,
                      rejected_invalid_check_digit_count = EXCLUDED.rejected_invalid_check_digit_count,
                      rejected_nonpositive_price_count = EXCLUDED.rejected_nonpositive_price_count,
                      xml_recover_errors = EXCLUDED.xml_recover_errors,
                      error_summary = NULL,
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
                    parsed.rejected_weighted_count,
                    parsed.rejected_short_code_count,
                    parsed.rejected_invalid_check_digit_count,
                    parsed.rejected_nonpositive_price_count,
                    parsed.recover_errors,
                ),
            )
        conn.commit()
        return IngestionOutcome(
            chain_id=effective_chain,
            file_name=file_name,
            file_type="PromoFull",
            status="SUCCESS",
            rows_read=parsed.rows_read,
            rows_loaded=parsed.rows_loaded,
            rows_rejected=parsed.rows_rejected,
            invalid_ean13_check_count=parsed.invalid_ean13_check_count,
            rejected_weighted_count=parsed.rejected_weighted_count,
            rejected_short_code_count=parsed.rejected_short_code_count,
            rejected_invalid_check_digit_count=parsed.rejected_invalid_check_digit_count,
            rejected_nonpositive_price_count=parsed.rejected_nonpositive_price_count,
            xml_recover_errors=parsed.recover_errors,
        )
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        err = f"{type(exc).__name__}: {exc}"
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ingestion_files
                  (chain_id, file_name, file_type, file_published_at, file_hash, status, error_summary)
                VALUES (%s, %s, 'PromoFull', %s, %s, 'FAILED', %s)
                ON CONFLICT (chain_id, file_name, file_hash) DO UPDATE
                  SET status = 'FAILED', error_summary = EXCLUDED.error_summary, processed_at = NOW();
                """,
                (chain_id, file_name, published_at, file_hash, err[:1000]),
            )
        conn.commit()
        return IngestionOutcome(chain_id, file_name, "PromoFull", "FAILED", error_summary=err)


def load_categories_csv(csv_path: Path) -> list[dict[str, str | None]]:
    """Validate and parse `data/categories.csv` (`slug,parent_slug,name_he,default_unit`)."""
    if not csv_path.is_file():
        raise FileNotFoundError(f"Categories CSV does not exist: {csv_path}")

    rows_out: list[dict[str, str | None]] = []
    seen_slugs: set[str] = set()
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        required = {"slug", "parent_slug", "name_he", "default_unit"}
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise ValueError(f"Invalid header in {csv_path}: expected {sorted(required)}")

        for idx, row in enumerate(reader, start=2):
            slug = (row.get("slug") or "").strip()
            parent = (row.get("parent_slug") or "").strip() or None
            name_he = (row.get("name_he") or "").strip()
            default_unit = (row.get("default_unit") or "").strip()
            if not slug or not name_he:
                raise ValueError(f"Empty slug or name_he at {csv_path}:{idx}")
            if slug in seen_slugs:
                raise ValueError(f"Duplicate category slug '{slug}' at {csv_path}:{idx}")
            if default_unit not in ("g", "ml", "unit"):
                raise ValueError(f"Invalid default_unit '{default_unit}' for '{slug}' at {csv_path}:{idx}")
            seen_slugs.add(slug)
            rows_out.append(
                {
                    "slug": slug,
                    "parent_slug": parent,
                    "name_he": name_he,
                    "default_unit": default_unit,
                }
            )

    if "other" not in seen_slugs:
        raise ValueError(f"Categories CSV {csv_path} must include fallback category 'other'")
    for r in rows_out:
        p = r["parent_slug"]
        if p is not None and p not in seen_slugs:
            raise ValueError(f"Category '{r['slug']}' references unknown parent_slug '{p}'")
    return rows_out


def seed_categories_from_csv(conn: psycopg.Connection, csv_path: Path) -> int:
    """Idempotently upsert all canonical categories from `data/categories.csv` into `categories`."""
    cat_rows = load_categories_csv(csv_path)
    # Upsert parents (parent_slug IS NULL) first, then children
    ordered = [r for r in cat_rows if r["parent_slug"] is None] + [
        r for r in cat_rows if r["parent_slug"] is not None
    ]
    with conn.cursor() as cur:
        for r in ordered:
            cur.execute(
                """
                INSERT INTO categories (slug, parent_slug, name_he, default_unit)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (slug) DO UPDATE
                  SET parent_slug = EXCLUDED.parent_slug,
                      name_he = EXCLUDED.name_he,
                      default_unit = EXCLUDED.default_unit;
                """,
                (r["slug"], r["parent_slug"], r["name_he"], r["default_unit"]),
            )
    conn.commit()
    return len(ordered)


def recompute_all_product_sizes(conn: psycopg.Connection) -> dict[str, object]:
    """Idempotently recompute canonical display_name, package size, size_conflict, and search_text
    across all products from `product_name_observations`, preserving MANUAL overrides and M3 enrichments,
    and return SPEC Section 10 (A4) coverage metrics."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT o.barcode, o.chain_id, o.raw_name, o.quantity, o.unit_of_measure, o.unit_qty,
                   p.manufacturer, p.brand, c.name_he, p.classification_source
              FROM product_name_observations o
              JOIN products p ON p.barcode = o.barcode
              LEFT JOIN categories c ON c.slug = p.category_slug
             ORDER BY o.barcode ASC, o.chain_id ASC;
            """
        )
        obs_by_bc: dict[str, list[dict[str, object]]] = {}
        extra_by_bc: dict[str, tuple[str | None, str | None, str | None, bool]] = {}
        for bc, cid, rname, qty, uom, uq, mfg, brd, cat_he, cls_src in cur.fetchall():
            bc_s = str(bc)
            obs_by_bc.setdefault(bc_s, []).append(
                {
                    "chain_id": str(cid),
                    "raw_name": str(rname),
                    "quantity": Decimal(str(qty)) if qty is not None else None,
                    "unit_of_measure": uom,
                    "unit_qty": uq,
                }
            )
            extra_by_bc[bc_s] = (mfg, brd, cat_he, str(cls_src) == "MANUAL")

        manual_skipped = 0
        to_update: list[tuple[object, ...]] = []
        for bc, obs_list in obs_by_bc.items():
            mfg, brd, cat_he, is_manual = extra_by_bc[bc]
            if is_manual:
                manual_skipped += 1
                continue
            resolved = resolve_product_canonical(obs_list)
            dname = str(resolved["display_name"] or bc)[:255]
            stext = normalize_search_text(dname, mfg, brd, cat_he)
            to_update.append(
                (
                    bc,
                    dname,
                    stext,
                    resolved["normalized_amount"],
                    resolved["normalized_unit"],
                    resolved["pack_count"],
                    resolved["size_source"],
                    resolved["size_conflict"],
                )
            )

        if to_update:
            cur.execute(
                """
                CREATE TEMP TABLE tmp_recompute_sizes (
                  barcode VARCHAR(20) NOT NULL,
                  display_name VARCHAR(255) NOT NULL,
                  search_text TEXT NOT NULL,
                  normalized_amount NUMERIC(10,2),
                  normalized_unit VARCHAR(10),
                  pack_count INT NOT NULL,
                  size_source VARCHAR(20) NOT NULL,
                  size_conflict BOOLEAN NOT NULL
                ) ON COMMIT DROP;
                """
            )
            with cur.copy(
                """
                COPY tmp_recompute_sizes (
                  barcode, display_name, search_text, normalized_amount,
                  normalized_unit, pack_count, size_source, size_conflict
                ) FROM STDIN
                """
            ) as copy_res:
                for row in to_update:
                    copy_res.write_row(row)

            cur.execute(
                """
                UPDATE products p
                   SET display_name = r.display_name,
                       search_text = r.search_text,
                       normalized_amount = r.normalized_amount,
                       normalized_unit = r.normalized_unit,
                       pack_count = r.pack_count,
                       size_source = r.size_source,
                       size_conflict = r.size_conflict,
                       updated_at = NOW()
                  FROM tmp_recompute_sizes r
                 WHERE p.barcode = r.barcode
                   AND p.classification_source <> 'MANUAL'
                   AND (
                     p.display_name IS DISTINCT FROM r.display_name
                     OR p.search_text IS DISTINCT FROM r.search_text
                     OR p.normalized_amount IS DISTINCT FROM r.normalized_amount
                     OR p.normalized_unit IS DISTINCT FROM r.normalized_unit
                     OR p.pack_count IS DISTINCT FROM r.pack_count
                     OR p.size_source IS DISTINCT FROM r.size_source
                     OR p.size_conflict IS DISTINCT FROM r.size_conflict
                   );
                """
            )
            rows_changed = cur.rowcount
        else:
            rows_changed = 0

        # Refresh search_text on MANUAL rows too in case category name_he changed
        cur.execute(
            """
            SELECT p.barcode, p.display_name, p.manufacturer, p.brand, c.name_he, p.search_text
              FROM products p
              LEFT JOIN categories c ON c.slug = p.category_slug
             WHERE p.classification_source = 'MANUAL';
            """
        )
        for bc, dn, mfg, brd, cat_he, cur_st in cur.fetchall():
            new_st = normalize_search_text(dn, mfg, brd, cat_he)
            if new_st != cur_st:
                cur.execute("UPDATE products SET search_text = %s WHERE barcode = %s;", (new_st, bc))

        cur.execute(
            """
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE normalized_amount IS NOT NULL AND normalized_unit IN ('g', 'ml', 'unit')) AS resolved_any,
                   COUNT(*) FILTER (WHERE normalized_amount IS NOT NULL AND normalized_unit IN ('g', 'ml')) AS resolved_gml,
                   COUNT(*) FILTER (WHERE normalized_amount IS NOT NULL AND normalized_unit = 'unit') AS resolved_unit,
                   COUNT(*) FILTER (WHERE normalized_amount IS NULL OR size_source = 'NONE') AS unresolved_none,
                   COUNT(*) FILTER (WHERE size_source = 'XML_FIELDS') AS src_xml,
                   COUNT(*) FILTER (WHERE size_source = 'NAME_REGEX') AS src_regex,
                   COUNT(*) FILTER (WHERE size_source = 'NONE') AS src_none,
                   COUNT(*) FILTER (WHERE size_conflict = TRUE) AS size_conflicts
              FROM products;
            """
        )
        (
            total,
            resolved_any,
            resolved_gml,
            resolved_unit,
            unresolved_none,
            src_xml,
            src_regex,
            src_none,
            size_conflicts,
        ) = cur.fetchone()

        cur.execute(
            """
            WITH active_bcs AS (
              SELECT DISTINCT v.barcode
                FROM v_current_prices v
                JOIN stores s ON s.id = v.store_id
                JOIN chains c ON c.chain_id = s.chain_id
               WHERE s.is_tracked = TRUE AND c.is_active = TRUE
            )
            SELECT COUNT(*),
                   COUNT(*) FILTER (WHERE p.normalized_amount IS NOT NULL AND p.normalized_unit IN ('g', 'ml', 'unit')),
                   COUNT(*) FILTER (WHERE p.normalized_amount IS NOT NULL AND p.normalized_unit IN ('g', 'ml')),
                   COUNT(*) FILTER (WHERE p.size_conflict = TRUE)
              FROM products p
              JOIN active_bcs a ON a.barcode = p.barcode;
            """
        )
        act_total, act_any, act_gml, act_conflicts = cur.fetchone()
    conn.commit()

    tot = int(total or 0)
    act_tot = int(act_total or 0)
    return {
        "total_products": tot,
        "rows_changed": int(rows_changed),
        "manual_source_skipped": manual_skipped,
        "resolved_any_count": int(resolved_any or 0),
        "resolved_any_coverage_pct": round(100.0 * int(resolved_any or 0) / tot, 2) if tot else 0.0,
        "resolved_gml_count": int(resolved_gml or 0),
        "resolved_gml_coverage_pct": round(100.0 * int(resolved_gml or 0) / tot, 2) if tot else 0.0,
        "resolved_unit_count": int(resolved_unit or 0),
        "unresolved_none_count": int(unresolved_none or 0),
        "by_size_source": {
            "XML_FIELDS": int(src_xml or 0),
            "NAME_REGEX": int(src_regex or 0),
            "NONE": int(src_none or 0),
        },
        "size_conflict_count": int(size_conflicts or 0),
        "active_products": {
            "total": act_tot,
            "resolved_any_count": int(act_any or 0),
            "resolved_any_coverage_pct": round(100.0 * int(act_any or 0) / act_tot, 2) if act_tot else 0.0,
            "resolved_gml_count": int(act_gml or 0),
            "resolved_gml_coverage_pct": round(100.0 * int(act_gml or 0) / act_tot, 2) if act_tot else 0.0,
            "size_conflict_count": int(act_conflicts or 0),
        },
    }
