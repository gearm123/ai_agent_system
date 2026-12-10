"""Voice calls on a company's Twilio number: its settings, and the one-time token of each call.

Revision ID: 074_voice
Revises: 073_line
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "074_voice"
down_revision: Union[str, None] = "073_line"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    table = "twilio_connections"
    op.add_column(table, sa.Column("voice_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column(table, sa.Column("voice_greeting", sa.Text(), nullable=False, server_default=""))
    op.add_column(table, sa.Column("voice_language", sa.String(8), nullable=False, server_default="en"))
    op.add_column(table, sa.Column("voice_name", sa.String(40), nullable=False, server_default="Kore"))
    op.create_table(
        "voice_calls",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("connection_id", sa.String(36), sa.ForeignKey("twilio_connections.id"), nullable=False),
        sa.Column("call_sid", sa.String(64), nullable=False),
        sa.Column("caller", sa.String(20), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_voice_calls_connection_id", "voice_calls", ["connection_id"])


def downgrade() -> None:
    op.drop_table("voice_calls")
    for column in ("voice_name", "voice_language", "voice_greeting", "voice_enabled"):
        op.drop_column("twilio_connections", column)
