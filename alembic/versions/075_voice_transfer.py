"""Voice calls: transfer to staff (numbers, hours, ring time), and what is known about each call.

Revision ID: 075_voice_transfer
Revises: 074_voice
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "075_voice_transfer"
down_revision: Union[str, None] = "074_voice"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    table = "twilio_connections"
    op.add_column(table, sa.Column("voice_transfer_numbers", sa.JSON(), nullable=True))
    op.add_column(table, sa.Column("voice_hours", sa.JSON(), nullable=True))
    op.add_column(table, sa.Column("voice_ring_seconds", sa.Integer(), nullable=False, server_default="20"))
    op.add_column("voice_calls", sa.Column("conversation_id", sa.String(36), nullable=True))
    op.add_column("voice_calls", sa.Column("summary", sa.Text(), nullable=False, server_default=""))
    op.add_column("voice_calls", sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("voice_calls", sa.Column("voicemail_url", sa.Text(), nullable=True))


def downgrade() -> None:
    for column in ("voicemail_url", "ended_at", "summary", "conversation_id"):
        op.drop_column("voice_calls", column)
    for column in ("voice_ring_seconds", "voice_hours", "voice_transfer_numbers"):
        op.drop_column("twilio_connections", column)
