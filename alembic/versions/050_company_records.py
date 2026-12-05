"""Company API catalogs and their synced records.

Revision ID: 050_company_records
Revises: 049_mcp_servers
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "050_company_records"
down_revision: Union[str, None] = "049_mcp_servers"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("customer_configs", sa.Column("company_api_catalogs", sa.JSON(), nullable=True))
    op.create_table(
        "company_records",
        sa.Column("customer_id", sa.String(length=100), sa.ForeignKey("customers.id"), primary_key=True),
        sa.Column("item_id", sa.String(length=200), primary_key=True),
        sa.Column("path", sa.String(length=200), nullable=False),
        sa.Column("name", sa.String(length=500), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("company_records")
    op.drop_column("customer_configs", "company_api_catalogs")
