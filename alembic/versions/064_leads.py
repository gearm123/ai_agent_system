"""Website leads: a lead marker on contacts, and the per-company CRM push settings.

Revision ID: 064_leads
Revises: 063_webhooks
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "064_leads"
down_revision: Union[str, None] = "063_webhooks"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("contacts", sa.Column("phone", sa.String(50), nullable=True))
    op.add_column("contacts", sa.Column("lead_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("contacts", sa.Column("lead_interest", sa.Text(), nullable=False, server_default=""))
    op.add_column("contacts", sa.Column("lead_summary", sa.Text(), nullable=False, server_default=""))
    op.add_column("contacts", sa.Column("lead_conversation_id", sa.String(36), nullable=True))
    op.add_column("contacts", sa.Column("lead_push", sa.JSON(), nullable=True))
    op.add_column("customer_configs", sa.Column("lead_config", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("customer_configs") as batch:
        batch.drop_column("lead_config")
    with op.batch_alter_table("contacts") as batch:
        for name in ("lead_push", "lead_conversation_id", "lead_summary", "lead_interest", "lead_at", "phone"):
            batch.drop_column(name)
