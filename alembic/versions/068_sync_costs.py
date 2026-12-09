"""The Gemini cost of source syncing and indexing.

Revision ID: 068_sync_costs
Revises: 067_client_actions
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "068_sync_costs"
down_revision: Union[str, None] = "067_client_actions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "sync_costs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("customer_id", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("thinking_tokens", sa.Integer(), nullable=True),
        sa.Column("cached_tokens", sa.Integer(), nullable=True),
        sa.Column("cost", sa.Float(), nullable=True),
    )
    op.create_index("ix_sync_costs_customer_started", "sync_costs", ["customer_id", "started_at"])


def downgrade() -> None:
    op.drop_table("sync_costs")
