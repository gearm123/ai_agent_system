"""Per-company Facebook Pages (Messenger and Instagram Direct) and their chats.

Revision ID: 059_meta_messaging
Revises: 058_whatsapp
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "059_meta_messaging"
down_revision: Union[str, None] = "058_whatsapp"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "meta_pages",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("company_id", sa.String(length=100), sa.ForeignKey("customers.id"), nullable=False, unique=True),
        sa.Column("widget_id", sa.String(length=36), sa.ForeignKey("widgets.id"), nullable=False),
        sa.Column("page_id", sa.String(length=40), nullable=False, unique=True),
        sa.Column("instagram_id", sa.String(length=40), nullable=True),
        sa.Column("token_enc", sa.Text(), nullable=False),
        sa.Column("app_secret_enc", sa.Text(), nullable=False),
        sa.Column("verify_token_enc", sa.Text(), nullable=False),
        sa.Column("page_name", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "meta_chats",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("company_id", sa.String(length=100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("bot_id", sa.String(length=36), sa.ForeignKey("meta_pages.id"), nullable=False),
        sa.Column("channel", sa.String(length=20), nullable=False),
        sa.Column("chat_id", sa.String(length=40), nullable=False),
        sa.Column("contact_id", sa.String(length=36), sa.ForeignKey("contacts.id"), nullable=False),
        sa.Column("contact_session_id", sa.String(length=36), sa.ForeignKey("contact_sessions.id"), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), sa.ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("last_inbound_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("bot_id", "channel", "chat_id", name="uq_meta_chats_bot_channel_chat"),
    )
    op.create_index("ix_meta_chats_company_id", "meta_chats", ["company_id"])


def downgrade() -> None:
    op.drop_table("meta_chats")
    op.drop_table("meta_pages")
