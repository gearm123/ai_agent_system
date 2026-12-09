"""Slack messages with buttons, and the claim on a changes decision.

Revision ID: 070_slack_cards
Revises: 069_slack
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "070_slack_cards"
down_revision: Union[str, None] = "069_slack"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "slack_cards",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("conversation_id", sa.String(36), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("ref_id", sa.String(36), nullable=False, unique=True),
        sa.Column("channel", sa.String(32), nullable=False),
        sa.Column("ts", sa.String(32), nullable=False),
        sa.Column("hebrew", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_slack_cards_company_id", "slack_cards", ["company_id"])
    op.add_column("messages", sa.Column("deciding_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "deciding_at")
    op.drop_table("slack_cards")
