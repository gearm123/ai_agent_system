"""The reading of the moment each dating draft was written in.

Revision ID: 054_draft_mode
Revises: 053_skipped_chats
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "054_draft_mode"
down_revision: Union[str, None] = "053_skipped_chats"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("drafts", sa.Column("mode", sa.String(20), nullable=True))
    op.add_column("drafts", sa.Column("mode_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("drafts", "mode_reason")
    op.drop_column("drafts", "mode")
