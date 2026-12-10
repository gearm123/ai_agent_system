"""A company's LINE connection and its LINE chats.

Revision ID: 073_line
Revises: 072_twilio_sms
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "073_line"
down_revision: Union[str, None] = "072_twilio_sms"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "line_connections",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(100), sa.ForeignKey("customers.id"), nullable=False, unique=True),
        sa.Column("widget_id", sa.String(36), sa.ForeignKey("widgets.id"), nullable=False),
        sa.Column("channel_id", sa.String(20), nullable=False),
        sa.Column("secret_enc", sa.Text(), nullable=False),
        sa.Column("token_enc", sa.Text(), nullable=False),
        sa.Column("bot_user_id", sa.String(40), nullable=False, unique=True),
        sa.Column("bot_name", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "line_chats",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("bot_id", sa.String(36), sa.ForeignKey("line_connections.id"), nullable=False),
        sa.Column("chat_id", sa.String(40), nullable=False),
        sa.Column("contact_id", sa.String(36), sa.ForeignKey("contacts.id"), nullable=False),
        sa.Column("contact_session_id", sa.String(36), sa.ForeignKey("contact_sessions.id"), nullable=False),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("language", sa.String(2), nullable=False),
        sa.Column("unfollowed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("bot_id", "chat_id", name="uq_line_chats_bot_chat"),
    )
    op.create_index("ix_line_chats_company_id", "line_chats", ["company_id"])


def downgrade() -> None:
    op.drop_table("line_chats")
    op.drop_table("line_connections")
