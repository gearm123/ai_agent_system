"""Per-company settings, access keys, and sync status.

Revision ID: 008_company_secrets
Revises: 007_connections
Create Date: 2026-11-27
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "008_company_secrets"
down_revision: Union[str, None] = "007_connections"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "customer_configs",
        sa.Column("customer_id", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("website_url", sa.Text(), nullable=False),
        sa.Column("company_api_mode", sa.String(length=20), nullable=False),
        sa.Column("company_api_base_url", sa.Text(), nullable=False),
        sa.Column("drive_folders_json", sa.Text(), nullable=False),
        sa.Column("google_delegated_user", sa.String(length=320), nullable=False),
        sa.Column("imap_host", sa.String(length=200), nullable=False),
        sa.Column("imap_user", sa.String(length=320), nullable=False),
        sa.Column("smtp_host", sa.String(length=200), nullable=False),
        sa.Column("smtp_port", sa.Integer(), nullable=False),
        sa.Column("smtp_user", sa.String(length=320), nullable=False),
        sa.Column("smtp_from", sa.String(length=320), nullable=False),
        sa.Column("microsoft_tenant_id", sa.String(length=100), nullable=False),
        sa.Column("microsoft_client_id", sa.String(length=100), nullable=False),
        sa.Column("microsoft_user", sa.String(length=320), nullable=False),
        sa.Column("secrets_enc", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"]),
        sa.PrimaryKeyConstraint("customer_id"),
    )
    op.create_table(
        "company_keys",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("customer_id", sa.String(length=100), nullable=False),
        sa.Column("user_id", sa.String(length=200), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("prefix", sa.String(length=12), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key_hash"),
    )
    op.create_index("ix_company_keys_customer_id", "company_keys", ["customer_id"])
    op.create_table(
        "indexed_items",
        sa.Column("customer_id", sa.String(length=100), nullable=False),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.Column("item_id", sa.String(length=500), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"]),
        sa.PrimaryKeyConstraint("customer_id", "source", "item_id"),
    )
    op.create_table(
        "source_syncs",
        sa.Column("customer_id", sa.String(length=100), nullable=False),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("items", sa.Integer(), nullable=False),
        sa.Column("chunks", sa.Integer(), nullable=False),
        sa.Column("removed", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"]),
        sa.PrimaryKeyConstraint("customer_id", "source"),
    )


def downgrade() -> None:
    op.drop_table("source_syncs")
    op.drop_table("indexed_items")
    op.drop_index("ix_company_keys_customer_id", table_name="company_keys")
    op.drop_table("company_keys")
    op.drop_table("customer_configs")
