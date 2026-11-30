"""Add xml_recover_errors column and data-integrity CHECK constraints.

Revision ID: 0004_review_hardening
Revises: 0003_product_images
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0004_review_hardening"
down_revision: Union[str, None] = "0003_product_images"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE ingestion_files
          ADD COLUMN IF NOT EXISTS xml_recover_errors INT NOT NULL DEFAULT 0;

        ALTER TABLE stores
          ADD CONSTRAINT ck_stores_match_quality
          CHECK (match_quality IS NULL OR match_quality IN ('precise', 'needs_manual_check'));

        ALTER TABLE categories
          ADD CONSTRAINT ck_categories_default_unit
          CHECK (default_unit IN ('g', 'ml', 'unit'));

        ALTER TABLE products
          ADD CONSTRAINT ck_products_normalized_unit
          CHECK (normalized_unit IS NULL OR normalized_unit IN ('g', 'ml', 'unit')),
          ADD CONSTRAINT ck_products_size_source
          CHECK (size_source IN ('XML_FIELDS', 'NAME_REGEX', 'NONE')),
          ADD CONSTRAINT ck_products_classification_status
          CHECK (classification_status IN ('PENDING', 'DONE', 'NEEDS_REVIEW', 'FAILED')),
          ADD CONSTRAINT ck_products_pack_count_positive
          CHECK (pack_count >= 1);

        ALTER TABLE ingestion_files
          ADD CONSTRAINT ck_ingestion_files_type
          CHECK (file_type IN ('Stores', 'PriceFull', 'PromoFull', 'Price', 'Promo')),
          ADD CONSTRAINT ck_ingestion_files_status
          CHECK (status IN ('SUCCESS', 'FAILED', 'PARTIAL'));
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE ingestion_files
          DROP CONSTRAINT IF EXISTS ck_ingestion_files_status,
          DROP CONSTRAINT IF EXISTS ck_ingestion_files_type,
          DROP COLUMN IF EXISTS xml_recover_errors;

        ALTER TABLE products
          DROP CONSTRAINT IF EXISTS ck_products_pack_count_positive,
          DROP CONSTRAINT IF EXISTS ck_products_classification_status,
          DROP CONSTRAINT IF EXISTS ck_products_size_source,
          DROP CONSTRAINT IF EXISTS ck_products_normalized_unit;

        ALTER TABLE categories
          DROP CONSTRAINT IF EXISTS ck_categories_default_unit;

        ALTER TABLE stores
          DROP CONSTRAINT IF EXISTS ck_stores_match_quality;
        """
    )
