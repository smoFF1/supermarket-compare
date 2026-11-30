"""Add image_url and image_checked_at columns to products.

Revision ID: 0003_product_images
Revises: 0002_m2_stores_and_rejections
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0003_product_images"
down_revision: Union[str, None] = "0002_m2_stores_and_rejections"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE products
          ADD COLUMN IF NOT EXISTS image_url VARCHAR(500),
          ADD COLUMN IF NOT EXISTS image_checked_at TIMESTAMPTZ;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE products
          DROP COLUMN IF EXISTS image_checked_at,
          DROP COLUMN IF EXISTS image_url;
        """
    )
