"""Monthly AI usage limit per company. Every column is nullable and no row is filled, so existing companies keep no limit.

Revision ID: 065_usage_limit
Revises: 064_leads
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "065_usage_limit"
down_revision: Union[str, None] = "064_leads"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("customers", sa.Column("monthly_limit_ils", sa.Float(), nullable=True))
    op.add_column("customers", sa.Column("topup_ils", sa.Float(), nullable=True))
    op.add_column("customers", sa.Column("topup_month", sa.String(7), nullable=True))
    op.add_column("customers", sa.Column("usage_alerts", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("customers") as batch:
        for name in ("usage_alerts", "topup_month", "topup_ils", "monthly_limit_ils"):
            batch.drop_column(name)
