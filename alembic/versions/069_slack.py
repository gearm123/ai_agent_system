"""The Slack workspace a company installed the platform's app in.

Revision ID: 069_slack
Revises: 068_sync_costs
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "069_slack"
down_revision: Union[str, None] = "068_sync_costs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "slack_workspaces",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(100), sa.ForeignKey("customers.id"), nullable=False, unique=True),
        sa.Column("team_id", sa.String(32), nullable=False, unique=True),
        sa.Column("team_name", sa.String(200), nullable=False),
        sa.Column("bot_user_id", sa.String(32), nullable=False),
        sa.Column("bot_token_enc", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("slack_workspaces")
