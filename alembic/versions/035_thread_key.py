"""One conversation per user and thread key, for the browser extension.

Revision ID: 035_thread_key
Revises: 034_dating_playbook
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "035_thread_key"
down_revision: Union[str, None] = "034_dating_playbook"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column() -> bool:
    return any(column["name"] == "thread_key" for column in sa.inspect(op.get_bind()).get_columns("conversations"))


def upgrade() -> None:
    if _has_column():
        return
    with op.batch_alter_table("conversations") as batch:
        batch.add_column(sa.Column("thread_key", sa.String(500), nullable=True))
    op.create_index("uq_conversations_thread", "conversations", ["customer_id", "user_id", "thread_key"], unique=True)


def downgrade() -> None:
    if not _has_column():
        return
    op.drop_index("uq_conversations_thread", table_name="conversations")
    with op.batch_alter_table("conversations") as batch:
        batch.drop_column("thread_key")
