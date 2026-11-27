"""Human handoff on a conversation, and a staff author on messages.

Revision ID: 011_handoff
Revises: 010_approvals_and_schedules
Create Date: 2026-11-27
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "011_handoff"
down_revision: Union[str, None] = "010_approvals_and_schedules"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "conversations",
        sa.Column("handled_by", sa.String(length=20), nullable=False, server_default="agent"),
    )
    op.add_column("conversations", sa.Column("assigned_to", sa.String(length=200), nullable=True))
    op.add_column("conversations", sa.Column("escalation_reason", sa.Text(), nullable=True))
    op.add_column("conversations", sa.Column("escalation_summary", sa.Text(), nullable=True))
    op.add_column("conversations", sa.Column("escalated_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_conversations_handoff", "conversations", ["customer_id", "handled_by"])
    op.add_column("messages", sa.Column("author_id", sa.String(length=200), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "author_id")
    op.drop_index("ix_conversations_handoff", table_name="conversations")
    op.drop_column("conversations", "escalated_at")
    op.drop_column("conversations", "escalation_summary")
    op.drop_column("conversations", "escalation_reason")
    op.drop_column("conversations", "assigned_to")
    op.drop_column("conversations", "handled_by")
