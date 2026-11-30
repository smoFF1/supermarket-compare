"""M2.2: restore price_per_100 in v_current_prices for matching-name ratio warnings and strip promo markers.

Revision ID: 0006_m2_2_cleanup
Revises: 0005_m2_1_cleanup
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

from app.etl.normalize import normalize_search_text, strip_promo_markers

revision: str = "0006_m2_2_cleanup"
down_revision: Union[str, None] = "0005_m2_1_cleanup"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        DROP VIEW IF EXISTS v_current_prices;
        CREATE VIEW v_current_prices AS
        SELECT sp.store_id, sp.barcode, sp.price, sp.last_seen_at,
               p.category_slug, p.normalized_amount, p.normalized_unit, p.pack_count,
               p.size_conflict, p.price_ratio_suspect, p.classification_status,
               CASE WHEN NOT p.size_conflict
                         AND p.normalized_amount > 0 AND p.normalized_unit IN ('g','ml')
                    THEN sp.price / p.normalized_amount * 100 END AS price_per_100,
               CASE WHEN NOT p.size_conflict
                         AND p.pack_count > 0
                    THEN sp.price / p.pack_count END AS price_per_unit
          FROM store_prices sp
          JOIN products p USING (barcode)
         WHERE sp.last_seen_at > NOW() - INTERVAL '7 days';
        """
    )

    conn = op.get_bind()
    rows = conn.execute(
        text(
            """
            SELECT p.barcode, p.display_name, p.search_text, p.manufacturer, p.brand, c.name_he AS category_he
              FROM products p
              LEFT JOIN categories c ON c.slug = p.category_slug
             WHERE p.display_name LIKE '%מבצע%'
                OR p.search_text LIKE '%מבצע%';
            """
        )
    ).mappings().all()

    for r in rows:
        clean_dn = strip_promo_markers(r["display_name"]) or r["display_name"]
        if clean_dn != r["display_name"]:
            clean_st = normalize_search_text(clean_dn, r["manufacturer"], r["brand"], r["category_he"])
            conn.execute(
                text(
                    "UPDATE products SET display_name = :dn, search_text = :st WHERE barcode = :bc;"
                ),
                {"dn": clean_dn, "st": clean_st, "bc": r["barcode"]},
            )


def downgrade() -> None:
    op.execute(
        """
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
        """
    )
