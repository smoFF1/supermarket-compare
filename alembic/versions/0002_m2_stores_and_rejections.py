"""Add M2 store sub-chain metadata, match_quality, and per-reason rejection counts.

Revision ID: 0002_m2_stores_and_rejections
Revises: 0001_initial_schema
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0002_m2_stores_and_rejections"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE stores
          ADD COLUMN IF NOT EXISTS sub_chain_name VARCHAR(100),
          ADD COLUMN IF NOT EXISTS match_quality VARCHAR(30);

        ALTER TABLE ingestion_files
          ADD COLUMN IF NOT EXISTS rejected_weighted_count INT NOT NULL DEFAULT 0,
          ADD COLUMN IF NOT EXISTS rejected_short_code_count INT NOT NULL DEFAULT 0,
          ADD COLUMN IF NOT EXISTS rejected_invalid_check_digit_count INT NOT NULL DEFAULT 0,
          ADD COLUMN IF NOT EXISTS rejected_nonpositive_price_count INT NOT NULL DEFAULT 0;

        CREATE INDEX IF NOT EXISTS idx_product_name_obs_barcode
          ON product_name_observations (barcode);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS idx_product_name_obs_barcode;

        ALTER TABLE ingestion_files
          DROP COLUMN IF EXISTS rejected_nonpositive_price_count,
          DROP COLUMN IF EXISTS rejected_invalid_check_digit_count,
          DROP COLUMN IF EXISTS rejected_short_code_count,
          DROP COLUMN IF EXISTS rejected_weighted_count;

        ALTER TABLE stores
          DROP COLUMN IF EXISTS match_quality,
          DROP COLUMN IF EXISTS sub_chain_name;
        """
    )
