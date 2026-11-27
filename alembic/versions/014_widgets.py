"""Public chat widgets, customer contacts, and the conversation each contact owns.

Revision ID: 014_widgets
Revises: 013_orchestration
Create Date: 2026-11-27
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "014_widgets"
down_revision: Union[str, None] = "013_orchestration"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "widgets",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("company_id", sa.String(length=100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("public_key", sa.String(length=80), nullable=False),
        sa.Column("agent_name", sa.String(length=100), sa.ForeignKey("agents.name"), nullable=False),
        sa.Column("allowed_origins", sa.JSON(), nullable=False),
        sa.Column("branding", sa.JSON(), nullable=False),
        sa.Column("greeting", sa.Text(), nullable=False),
        sa.Column("language", sa.String(length=16), nullable=False),
        sa.Column("allow_guests", sa.Boolean(), nullable=False),
        sa.Column("identity_secret_enc", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_widgets_company_id", "widgets", ["company_id"])
    op.create_index("ix_widgets_public_key", "widgets", ["public_key"], unique=True)
    op.create_table(
        "contacts",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("company_id", sa.String(length=100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("buyer_id", sa.String(length=200), nullable=True),
        sa.Column("is_guest", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_contacts_company_id", "contacts", ["company_id"])
    op.create_index("ix_contacts_company_buyer", "contacts", ["company_id", "buyer_id"])
    op.create_index("ix_contacts_company_email", "contacts", ["company_id", "email"])
    op.create_table(
        "contact_sessions",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("contact_id", sa.String(length=36), sa.ForeignKey("contacts.id"), nullable=False),
        sa.Column("widget_id", sa.String(length=36), sa.ForeignKey("widgets.id"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_contact_sessions_token_hash", "contact_sessions", ["token_hash"], unique=True)
    op.create_index("ix_contact_sessions_contact_id", "contact_sessions", ["contact_id"])
    op.create_index("ix_contact_sessions_widget_id", "contact_sessions", ["widget_id"])
    op.create_table(
        "email_login_codes",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("widget_id", sa.String(length=36), sa.ForeignKey("widgets.id"), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_email_login_codes_widget_id", "email_login_codes", ["widget_id"])
    with op.batch_alter_table("conversations") as batch:
        batch.add_column(sa.Column("contact_id", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("contact_session_id", sa.String(length=36), nullable=True))
        batch.create_index("ix_conversations_contact_id", ["contact_id"])
        batch.create_index("ix_conversations_contact_session_id", ["contact_session_id"])
        batch.create_foreign_key("fk_conversations_contact", "contacts", ["contact_id"], ["id"])
        batch.create_foreign_key(
            "fk_conversations_contact_session",
            "contact_sessions",
            ["contact_session_id"],
            ["id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("conversations") as batch:
        batch.drop_constraint("fk_conversations_contact_session", type_="foreignkey")
        batch.drop_constraint("fk_conversations_contact", type_="foreignkey")
        batch.drop_index("ix_conversations_contact_session_id")
        batch.drop_index("ix_conversations_contact_id")
        batch.drop_column("contact_session_id")
        batch.drop_column("contact_id")
    op.drop_table("email_login_codes")
    op.drop_table("contact_sessions")
    op.drop_table("contacts")
    op.drop_table("widgets")
