"""Several Company API connections per company.

The existing Company API becomes the first connection where it is: its address, guide, allowed paths, write
mappings, catalogs and secret are not moved or rewritten, it is only given a name and a template key.

Revision ID: 060_api_connections
Revises: 059_meta_messaging
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "060_api_connections"
down_revision: Union[str, None] = "059_meta_messaging"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("customer_configs", sa.Column("company_api_name", sa.String(length=100), nullable=False, server_default=""))
    op.add_column("customer_configs", sa.Column("company_api_template", sa.String(length=40), nullable=False, server_default=""))
    op.create_table(
        "company_api_connections",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("customer_id", sa.String(length=100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("slug", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("auth", sa.String(length=200), nullable=False),
        sa.Column("token_enc", sa.Text(), nullable=False),
        sa.Column("guide", sa.Text(), nullable=False),
        sa.Column("paths", sa.JSON(), nullable=True),
        sa.Column("write_paths", sa.JSON(), nullable=True),
        sa.Column("catalogs", sa.JSON(), nullable=True),
        sa.Column("template", sa.String(length=40), nullable=False),
        sa.Column("removed", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("customer_id", "slug", name="uq_company_api_connections_slug"),
    )
    op.execute("UPDATE customer_configs SET company_api_name = 'Company API' WHERE TRIM(COALESCE(company_api_base_url, '')) <> ''")
    for key, host in (("hubspot", "https://api.hubapi.com"), ("pipedrive", "https://api.pipedrive.com")):
        op.execute(f"UPDATE customer_configs SET company_api_template = '{key}' WHERE company_api_base_url LIKE '{host}%'")


def downgrade() -> None:
    op.drop_table("company_api_connections")
    op.drop_column("customer_configs", "company_api_template")
    op.drop_column("customer_configs", "company_api_name")
