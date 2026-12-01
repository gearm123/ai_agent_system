"""Add a company API guide and auth style to the company settings.

Revision ID: 024_company_api_guide
Revises: 023_compacted_history
Create Date: 2026-12-01
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "024_company_api_guide"
down_revision: Union[str, None] = "023_compacted_history"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("customer_configs") as batch:
        batch.add_column(sa.Column("company_api_guide", sa.Text(), nullable=False, server_default=""))
        batch.add_column(sa.Column("company_api_auth", sa.String(length=200), nullable=False, server_default="bearer"))


def downgrade() -> None:
    with op.batch_alter_table("customer_configs") as batch:
        batch.drop_column("company_api_auth")
        batch.drop_column("company_api_guide")
