"""Catalog entries and source maps for each company data source.

Revision ID: 016_source_catalog
Revises: 015_staff_app
Create Date: 2026-11-27
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "016_source_catalog"
down_revision: Union[str, None] = "015_staff_app"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("source_syncs") as batch:
        batch.add_column(sa.Column("processed", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("failed", sa.Integer(), nullable=False, server_default="0"))
    op.create_table(
        "source_items",
        sa.Column("customer_id", sa.String(length=100), nullable=False),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.Column("item_id", sa.String(length=500), nullable=False),
        sa.Column("name", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("path", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("doc_type", sa.String(length=32), nullable=False, server_default="unknown"),
        sa.Column("entities", sa.JSON(), nullable=True),
        sa.Column("key_dates", sa.JSON(), nullable=True),
        sa.Column("owner_id", sa.String(length=200), nullable=True),
        sa.Column("item_date", sa.String(length=40), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"]),
        sa.PrimaryKeyConstraint("customer_id", "source", "item_id"),
    )
    op.create_index("ix_source_items_customer_source", "source_items", ["customer_id", "source"])
    op.create_table(
        "source_maps",
        sa.Column("customer_id", sa.String(length=100), nullable=False),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.Column("body", sa.JSON(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"]),
        sa.PrimaryKeyConstraint("customer_id", "source"),
    )


def downgrade() -> None:
    op.drop_table("source_maps")
    op.drop_index("ix_source_items_customer_source", table_name="source_items")
    op.drop_table("source_items")
    with op.batch_alter_table("source_syncs") as batch:
        batch.drop_column("failed")
        batch.drop_column("processed")
