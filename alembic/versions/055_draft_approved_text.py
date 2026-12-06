"""The text a draft was approved with, and its hash.

Revision ID: 055_draft_approved_text
Revises: 054_draft_mode
"""

import hashlib
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "055_draft_approved_text"
down_revision: Union[str, None] = "054_draft_mode"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("drafts", sa.Column("approved_text", sa.Text(), nullable=True))
    op.add_column("drafts", sa.Column("approved_hash", sa.String(64), nullable=True))
    bind = op.get_bind()
    for draft_id, text in bind.execute(sa.text("SELECT id, draft_text FROM drafts WHERE status IN ('approved', 'sending')")).all():
        bind.execute(
            sa.text("UPDATE drafts SET approved_text = :text, approved_hash = :hash WHERE id = :id"),
            {"text": text, "hash": hashlib.sha256(text.encode("utf-8")).hexdigest(), "id": draft_id},
        )


def downgrade() -> None:
    op.drop_column("drafts", "approved_hash")
    op.drop_column("drafts", "approved_text")
