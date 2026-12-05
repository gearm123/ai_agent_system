"""Per-company remote MCP servers.

Revision ID: 049_mcp_servers
Revises: 048_telegram
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "049_mcp_servers"
down_revision: Union[str, None] = "048_telegram"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "mcp_servers",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("company_id", sa.String(length=100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("name", sa.String(length=24), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("auth_type", sa.String(length=10), nullable=False),
        sa.Column("header_name", sa.String(length=100), nullable=False),
        sa.Column("secret_enc", sa.Text(), nullable=False),
        sa.Column("tools", sa.JSON(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("company_id", "name", name="uq_mcp_servers_company_name"),
    )


def downgrade() -> None:
    op.drop_table("mcp_servers")
