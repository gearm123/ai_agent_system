"""Drafts waiting for approval in the dating-coach automation.

Revision ID: 037_drafts
Revises: 036_personal_keys
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "037_drafts"
down_revision: Union[str, None] = "036_personal_keys"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table() -> bool:
    return sa.inspect(op.get_bind()).has_table("drafts")


def upgrade() -> None:
    if _has_table():
        return
    op.create_table(
        "drafts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("user_id", sa.String(200), nullable=False),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("conversations.id"), nullable=False),
        sa.Column("thread_key", sa.String(500), nullable=False),
        sa.Column("platform", sa.String(200), nullable=False),
        sa.Column("her_name", sa.String(200), nullable=False),
        sa.Column("her_last_messages", sa.Text(), nullable=False),
        sa.Column("draft_text", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_drafts_owner_status", "drafts", ["company_id", "user_id", "status"])
    op.create_index("ix_drafts_conversation_id", "drafts", ["conversation_id"])


def downgrade() -> None:
    if _has_table():
        op.drop_table("drafts")
