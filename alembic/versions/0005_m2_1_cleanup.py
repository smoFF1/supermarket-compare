"""M2.1: stores.last_file_published_at and products.price_ratio_suspect.

Revision ID: 0005_m2_1_cleanup
Revises: 0004_review_hardening
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0005_m2_1_cleanup"
down_revision: Union[str, None] = "0004_review_hardening"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        r"""
        ALTER TABLE stores
          ADD COLUMN IF NOT EXISTS last_file_published_at TIMESTAMPTZ;

        ALTER TABLE products
          ADD COLUMN IF NOT EXISTS price_ratio_suspect BOOLEAN NOT NULL DEFAULT FALSE;

        WITH pf AS (
          SELECT f.chain_id,
                 COALESCE(NULLIF(LTRIM((regexp_match(f.file_name, '^PriceFull\d{13}-(\d+)-(\d+)-'))[1], '0'), ''), '0') AS sub_id,
                 COALESCE(NULLIF(LTRIM((regexp_match(f.file_name, '^PriceFull\d{13}-(\d+)-(\d+)-'))[2], '0'), ''), '0') AS sc,
                 MAX(LEAST(f.processed_at, COALESCE(f.file_published_at, f.processed_at))) AS eff_pub_at
            FROM ingestion_files f
           WHERE f.file_type = 'PriceFull'
             AND f.status = 'SUCCESS'
             AND f.file_name ~ '^PriceFull\d{13}-\d+-\d+-'
           GROUP BY 1, 2, 3
        )
        UPDATE stores s
           SET last_file_published_at = pf.eff_pub_at
          FROM pf
         WHERE s.chain_id = pf.chain_id
           AND (
             (s.sub_chain_id = pf.sub_id AND s.store_code = pf.sc)
             OR (
               s.store_code = pf.sc
               AND (SELECT COUNT(*) FROM stores s2 WHERE s2.chain_id = s.chain_id AND s2.store_code = pf.sc) = 1
             )
           );

        UPDATE store_prices sp
           SET last_seen_at = LEAST(sp.last_seen_at, s.last_file_published_at)
          FROM stores s
         WHERE s.id = sp.store_id
           AND s.last_file_published_at IS NOT NULL
           AND sp.last_seen_at > s.last_file_published_at;

        DROP VIEW IF EXISTS v_current_prices;
        CREATE VIEW v_current_prices AS
        SELECT sp.store_id, sp.barcode, sp.price, sp.last_seen_at,
               p.category_slug, p.normalized_amount, p.normalized_unit, p.pack_count,
               p.size_conflict, p.price_ratio_suspect, p.classification_status,
               CASE WHEN NOT p.size_conflict AND NOT p.price_ratio_suspect
                         AND p.normalized_amount > 0 AND p.normalized_unit IN ('g','ml')
                    THEN sp.price / p.normalized_amount * 100 END AS price_per_100,
               CASE WHEN NOT p.size_conflict AND NOT p.price_ratio_suspect
                         AND p.pack_count > 0
                    THEN sp.price / p.pack_count END AS price_per_unit
          FROM store_prices sp
          JOIN products p USING (barcode)
         WHERE sp.last_seen_at > NOW() - INTERVAL '7 days';

        WITH multi_ratio AS (
          SELECT sp.barcode,
                 (COUNT(DISTINCT s.chain_id) >= 2
                  AND (MAX(sp.price) / NULLIF(MIN(sp.price), 0)) > 2.5) AS is_suspect
            FROM store_prices sp
            JOIN stores s ON s.id = sp.store_id
            JOIN chains c ON c.chain_id = s.chain_id
           WHERE s.is_tracked = TRUE
             AND c.is_active = TRUE
             AND sp.last_seen_at > NOW() - INTERVAL '7 days'
           GROUP BY sp.barcode
        )
        UPDATE products p
           SET price_ratio_suspect = COALESCE(m.is_suspect, FALSE)
          FROM (
            SELECT p2.barcode, m2.is_suspect
              FROM products p2
              LEFT JOIN multi_ratio m2 ON m2.barcode = p2.barcode
          ) m
         WHERE p.barcode = m.barcode
           AND p.price_ratio_suspect IS DISTINCT FROM COALESCE(m.is_suspect, FALSE);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP VIEW IF EXISTS v_current_prices;
        CREATE VIEW v_current_prices AS
        SELECT sp.store_id, sp.barcode, sp.price, sp.last_seen_at,
               p.category_slug, p.normalized_amount, p.normalized_unit, p.pack_count,
               p.size_conflict, p.classification_status,
               CASE WHEN p.normalized_amount > 0 AND p.normalized_unit IN ('g','ml')
                    THEN sp.price / p.normalized_amount * 100 END AS price_per_100,
               CASE WHEN p.pack_count > 0 THEN sp.price / p.pack_count END AS price_per_unit
          FROM store_prices sp
          JOIN products p USING (barcode)
         WHERE sp.last_seen_at > NOW() - INTERVAL '7 days';

        ALTER TABLE products DROP COLUMN IF EXISTS price_ratio_suspect;
        ALTER TABLE stores DROP COLUMN IF EXISTS last_file_published_at;
        """
    )
