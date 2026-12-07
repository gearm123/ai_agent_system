"""Per-company WhatsApp numbers and their chats.

Revision ID: 058_whatsapp
Revises: 057_change_revert_method_length
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "058_whatsapp"
down_revision: Union[str, None] = "057_change_revert_method_length"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "whatsapp_numbers",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("company_id", sa.String(length=100), sa.ForeignKey("customers.id"), nullable=False, unique=True),
        sa.Column("widget_id", sa.String(length=36), sa.ForeignKey("widgets.id"), nullable=False),
        sa.Column("phone_number_id", sa.String(length=40), nullable=False, unique=True),
        sa.Column("waba_id", sa.String(length=40), nullable=False),
        sa.Column("token_enc", sa.Text(), nullable=False),
        sa.Column("app_secret_enc", sa.Text(), nullable=False),
        sa.Column("verify_token_enc", sa.Text(), nullable=False),
        sa.Column("display_number", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "whatsapp_chats",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("company_id", sa.String(length=100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("bot_id", sa.String(length=36), sa.ForeignKey("whatsapp_numbers.id"), nullable=False),
        sa.Column("chat_id", sa.String(length=40), nullable=False),
        sa.Column("contact_id", sa.String(length=36), sa.ForeignKey("contacts.id"), nullable=False),
        sa.Column("contact_session_id", sa.String(length=36), sa.ForeignKey("contact_sessions.id"), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), sa.ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("last_inbound_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("bot_id", "chat_id", name="uq_whatsapp_chats_bot_chat"),
    )
    op.create_index("ix_whatsapp_chats_company_id", "whatsapp_chats", ["company_id"])


def downgrade() -> None:
    op.drop_table("whatsapp_chats")
    op.drop_table("whatsapp_numbers")
