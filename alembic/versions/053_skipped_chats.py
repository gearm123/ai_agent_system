"""Dating chats the automation left alone.

Revision ID: 053_skipped_chats
Revises: 052_draft_failure_reason
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "053_skipped_chats"
down_revision: Union[str, None] = "052_draft_failure_reason"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "skipped_chats",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("user_id", sa.String(200), nullable=False),
        sa.Column("thread_key", sa.String(500), nullable=False),
        sa.Column("her_name", sa.String(200), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("company_id", "user_id", "thread_key", name="uq_skipped_chats_thread"),
    )


def downgrade() -> None:
    op.drop_table("skipped_chats")
