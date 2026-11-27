"""Embeddings prepared for semantic search.

Revision ID: 004_passages
Revises: 003_customers
Create Date: 2026-11-26
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "004_passages"
down_revision: Union[str, None] = "003_customers"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "source_passages",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.Column("item_id", sa.String(length=200), nullable=False),
        sa.Column("item_name", sa.String(length=500), nullable=False),
        sa.Column("passage", sa.Text(), nullable=False),
        sa.Column("embedding", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_source_passages_source", "source_passages", ["source"])


def downgrade() -> None:
    op.drop_index("ix_source_passages_source", table_name="source_passages")
    op.drop_table("source_passages")
