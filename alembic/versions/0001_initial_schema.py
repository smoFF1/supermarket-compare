"""Initial SPEC v2.3 database schema and v_current_prices view.

Revision ID: 0001_initial_schema
Revises: None
Create Date: 2026-11-29
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis;")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;")

    op.execute(
        """
        CREATE TABLE chains (
          chain_id VARCHAR(20) PRIMARY KEY,
          name_he VARCHAR(100) NOT NULL,
          scraper_key VARCHAR(60) NOT NULL,
          publish_cadence_hours INT,
          is_active BOOLEAN NOT NULL DEFAULT TRUE
        );

        CREATE TABLE stores (
          id SERIAL PRIMARY KEY,
          chain_id VARCHAR(20) NOT NULL REFERENCES chains(chain_id),
          sub_chain_id VARCHAR(20) NOT NULL,
          store_code VARCHAR(20) NOT NULL,
          name VARCHAR(150) NOT NULL,
          address_raw VARCHAR(255),
          city VARCHAR(100),
          location GEOGRAPHY(POINT, 4326),
          coord_source VARCHAR(30),
          is_tracked BOOLEAN NOT NULL DEFAULT FALSE,
          last_synced_at TIMESTAMPTZ,
          UNIQUE (chain_id, sub_chain_id, store_code)
        );
        CREATE INDEX idx_stores_location ON stores USING GIST (location);

        CREATE TABLE categories (
          slug VARCHAR(80) PRIMARY KEY,
          parent_slug VARCHAR(80) REFERENCES categories(slug),
          name_he VARCHAR(100) NOT NULL,
          default_unit VARCHAR(10) NOT NULL
        );

        CREATE TABLE products (
          barcode VARCHAR(20) PRIMARY KEY,
          display_name VARCHAR(255) NOT NULL,
          search_text TEXT NOT NULL,
          manufacturer VARCHAR(150),
          brand VARCHAR(100),
          category_slug VARCHAR(80) REFERENCES categories(slug),
          normalized_amount NUMERIC(10,2),
          normalized_unit VARCHAR(10),
          pack_count INT NOT NULL DEFAULT 1,
          size_source VARCHAR(20) NOT NULL DEFAULT 'NONE',
          size_conflict BOOLEAN NOT NULL DEFAULT FALSE,
          attributes JSONB NOT NULL DEFAULT '{}'::jsonb,
          classification_status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
          confidence_score NUMERIC(3,2),
          enrichment_version INT NOT NULL DEFAULT 1,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX idx_products_search_trgm ON products USING GIN (search_text gin_trgm_ops);
        CREATE INDEX idx_products_category ON products (category_slug);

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
          price_updated_at TIMESTAMPTZ,
          last_seen_at TIMESTAMPTZ NOT NULL,
          PRIMARY KEY (store_id, barcode)
        );
        CREATE INDEX idx_store_prices_barcode_price ON store_prices (barcode, price);

        CREATE TABLE price_history (
          id BIGSERIAL PRIMARY KEY,
          store_id INT NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
          barcode VARCHAR(20) NOT NULL REFERENCES products(barcode) ON DELETE CASCADE,
          old_price NUMERIC(10,2),
          new_price NUMERIC(10,2) NOT NULL,
          valid_from TIMESTAMPTZ,
          recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX idx_price_history_lookup ON price_history (barcode, store_id, recorded_at DESC);

        CREATE TABLE store_promo_flags (
          store_id INT NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
          barcode VARCHAR(20) NOT NULL,
          promo_id VARCHAR(50) NOT NULL,
          club_id VARCHAR(100) NOT NULL DEFAULT '0',
          description TEXT,
          ends_at TIMESTAMPTZ,
          last_seen_at TIMESTAMPTZ NOT NULL,
          PRIMARY KEY (store_id, barcode, promo_id)
        );

        CREATE TABLE ingestion_files (
          id BIGSERIAL PRIMARY KEY,
          chain_id VARCHAR(20) NOT NULL REFERENCES chains(chain_id),
          file_name VARCHAR(255) NOT NULL,
          file_type VARCHAR(20) NOT NULL,
          file_published_at TIMESTAMPTZ,
          file_hash CHAR(64) NOT NULL,
          status VARCHAR(20) NOT NULL,
          rows_read INT DEFAULT 0,
          rows_loaded INT DEFAULT 0,
          rows_rejected INT DEFAULT 0,
          invalid_ean13_check_count INT DEFAULT 0,
          error_summary TEXT,
          processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          UNIQUE (chain_id, file_name, file_hash)
        );

        CREATE VIEW v_current_prices AS
        SELECT sp.store_id, sp.barcode, sp.price, sp.last_seen_at,
               p.category_slug, p.normalized_amount, p.normalized_unit, p.pack_count,
               p.size_conflict, p.classification_status,
               CASE WHEN p.normalized_amount > 0 AND p.normalized_unit IN ('g','ml')
                    THEN sp.price / p.normalized_amount * 100 END AS price_per_100,
               CASE WHEN p.pack_count > 0 THEN sp.price / p.pack_count END AS price_per_unit
        FROM store_prices sp JOIN products p USING (barcode)
        WHERE sp.last_seen_at > NOW() - INTERVAL '7 days';
        """
    )


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_current_prices;")
    op.execute("DROP TABLE IF EXISTS ingestion_files;")
    op.execute("DROP TABLE IF EXISTS store_promo_flags;")
    op.execute("DROP TABLE IF EXISTS price_history;")
    op.execute("DROP TABLE IF EXISTS store_prices;")
    op.execute("DROP TABLE IF EXISTS product_name_observations;")
    op.execute("DROP TABLE IF EXISTS products;")
    op.execute("DROP TABLE IF EXISTS categories;")
    op.execute("DROP TABLE IF EXISTS stores;")
    op.execute("DROP TABLE IF EXISTS chains;")
