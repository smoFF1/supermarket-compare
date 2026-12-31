"""M3: add classification_source and review_reason to products.

Revision ID: 0007_m3_classification
Revises: 0006_m2_2_cleanup
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007_m3_classification"
down_revision: Union[str, None] = "0006_m2_2_cleanup"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "products",
        sa.Column(
            "classification_source",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'NONE'"),
        ),
    )
    op.add_column(
        "products",
        sa.Column("review_reason", sa.String(length=50), nullable=True),
    )
    op.create_check_constraint(
        "ck_products_classification_source",
        "products",
        "classification_source IN ('NONE', 'DETERMINISTIC', 'LLM', 'MANUAL')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_products_classification_source", "products", type_="check")
    op.drop_column("products", "review_reason")
    op.drop_column("products", "classification_source")
