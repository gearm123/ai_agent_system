"""Add customer_signin to widgets. Off by default: visitors get one conversation and no sign-in.

Revision ID: 025_widget_customer_signin
Revises: 024_company_api_guide
Create Date: 2026-12-01
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "025_widget_customer_signin"
down_revision: Union[str, None] = "024_company_api_guide"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("widgets") as batch:
        batch.add_column(sa.Column("customer_signin", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("widgets") as batch:
        batch.drop_column("customer_signin")
