"""A company's Twilio connection, its SMS chats, and the numbers that opted out.

Revision ID: 072_twilio_sms
Revises: 071_teams
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "072_twilio_sms"
down_revision: Union[str, None] = "071_teams"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "twilio_connections",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(100), sa.ForeignKey("customers.id"), nullable=False, unique=True),
        sa.Column("widget_id", sa.String(36), sa.ForeignKey("widgets.id"), nullable=False),
        sa.Column("account_sid", sa.String(40), nullable=False),
        sa.Column("token_enc", sa.Text(), nullable=False),
        sa.Column("phone_number", sa.String(20), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "sms_chats",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("bot_id", sa.String(36), sa.ForeignKey("twilio_connections.id"), nullable=False),
        sa.Column("chat_id", sa.String(40), nullable=False),
        sa.Column("contact_id", sa.String(36), sa.ForeignKey("contacts.id"), nullable=False),
        sa.Column("contact_session_id", sa.String(36), sa.ForeignKey("contact_sessions.id"), nullable=False),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("bot_id", "chat_id", name="uq_sms_chats_bot_chat"),
    )
    op.create_index("ix_sms_chats_company_id", "sms_chats", ["company_id"])
    op.create_table(
        "sms_opt_outs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("phone", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("company_id", "phone", name="uq_sms_opt_outs_company_phone"),
    )


def downgrade() -> None:
    op.drop_table("sms_opt_outs")
    op.drop_table("sms_chats")
    op.drop_table("twilio_connections")
