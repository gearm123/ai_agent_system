"""Match lifecycle on dating-coach conversations.

Revision ID: 038_match_status
Revises: 037_drafts
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "038_match_status"
down_revision: Union[str, None] = "037_drafts"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns("conversations")}


def upgrade() -> None:
    existing = _columns()
    if "match_status" not in existing:
        op.add_column("conversations", sa.Column("match_status", sa.String(20), nullable=False, server_default="active"))
    if "close_reason" not in existing:
        op.add_column("conversations", sa.Column("close_reason", sa.String(20), nullable=True))
    if "closed_at" not in existing:
        op.add_column("conversations", sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    existing = _columns()
    for name in ("closed_at", "close_reason", "match_status"):
        if name in existing:
            op.drop_column("conversations", name)
