"""Staff sessions, sign-in tokens, and company branding for the staff app.

Revision ID: 015_staff_app
Revises: 014_widgets
Create Date: 2026-11-27
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "015_staff_app"
down_revision: Union[str, None] = "014_widgets"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("email", sa.String(length=320), nullable=True))
        batch.add_column(sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()))
        batch.create_index("ix_users_email", ["email"])
    with op.batch_alter_table("customer_configs") as batch:
        batch.add_column(sa.Column("branding", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("business_hours", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("custom_domains", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("embed_origins", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("embed_secret_enc", sa.Text(), nullable=False, server_default=""))
    op.create_table(
        "staff_sessions",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=200), nullable=False),
        sa.Column("customer_id", sa.String(length=100), nullable=True),
        sa.Column("platform_admin", sa.Boolean(), nullable=False),
        sa.Column("page_context", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_staff_sessions_token_hash", "staff_sessions", ["token_hash"], unique=True)
    op.create_index("ix_staff_sessions_user_id", "staff_sessions", ["user_id"])
    op.create_index("ix_staff_sessions_customer_id", "staff_sessions", ["customer_id"])
    op.create_table(
        "staff_login_tokens",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("purpose", sa.String(length=20), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("customer_id", sa.String(length=100), nullable=True),
        sa.Column("user_id", sa.String(length=200), nullable=True),
        sa.Column("role", sa.String(length=100), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_staff_login_tokens_token_hash", "staff_login_tokens", ["token_hash"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_staff_login_tokens_token_hash", table_name="staff_login_tokens")
    op.drop_table("staff_login_tokens")
    op.drop_index("ix_staff_sessions_customer_id", table_name="staff_sessions")
    op.drop_index("ix_staff_sessions_user_id", table_name="staff_sessions")
    op.drop_index("ix_staff_sessions_token_hash", table_name="staff_sessions")
    op.drop_table("staff_sessions")
    with op.batch_alter_table("customer_configs") as batch:
        batch.drop_column("embed_secret_enc")
        batch.drop_column("embed_origins")
        batch.drop_column("custom_domains")
        batch.drop_column("business_hours")
        batch.drop_column("branding")
    with op.batch_alter_table("users") as batch:
        batch.drop_index("ix_users_email")
        batch.drop_column("active")
        batch.drop_column("email")
