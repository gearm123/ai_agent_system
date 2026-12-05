"""Per-company Telegram bots and their chats.

Revision ID: 048_telegram
Revises: 047_last_company
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "048_telegram"
down_revision: Union[str, None] = "047_last_company"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "telegram_bots",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("company_id", sa.String(length=100), sa.ForeignKey("customers.id"), nullable=False, unique=True),
        sa.Column("widget_id", sa.String(length=36), sa.ForeignKey("widgets.id"), nullable=False),
        sa.Column("token_enc", sa.Text(), nullable=False),
        sa.Column("webhook_secret_hash", sa.String(length=64), nullable=False),
        sa.Column("bot_username", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "telegram_chats",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("company_id", sa.String(length=100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("bot_id", sa.String(length=36), sa.ForeignKey("telegram_bots.id"), nullable=False),
        sa.Column("chat_id", sa.String(length=40), nullable=False),
        sa.Column("contact_id", sa.String(length=36), sa.ForeignKey("contacts.id"), nullable=False),
        sa.Column("contact_session_id", sa.String(length=36), sa.ForeignKey("contact_sessions.id"), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), sa.ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("bot_id", "chat_id", name="uq_telegram_chats_bot_chat"),
    )
    op.create_index("ix_telegram_chats_company_id", "telegram_chats", ["company_id"])


def downgrade() -> None:
    op.drop_table("telegram_chats")
    op.drop_table("telegram_bots")
