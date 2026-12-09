"""The Microsoft tenant a company linked to the platform's Teams bot, and Teams cards with buttons.

Revision ID: 071_teams
Revises: 070_slack_cards
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "071_teams"
down_revision: Union[str, None] = "070_slack_cards"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "teams_tenants",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(100), sa.ForeignKey("customers.id"), nullable=False, unique=True),
        sa.Column("tenant_id", sa.String(64), nullable=True, unique=True),
        sa.Column("service_url", sa.String(300), nullable=False),
        sa.Column("link_code", sa.String(32), nullable=True),
        sa.Column("link_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "teams_cards",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("conversation_id", sa.String(36), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("ref_id", sa.String(36), nullable=False, unique=True),
        sa.Column("chat_id", sa.String(500), nullable=False),
        sa.Column("activity_id", sa.String(200), nullable=False),
        sa.Column("hebrew", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_teams_cards_company_id", "teams_cards", ["company_id"])


def downgrade() -> None:
    op.drop_table("teams_cards")
    op.drop_table("teams_tenants")
