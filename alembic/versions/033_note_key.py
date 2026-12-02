"""A note can carry a key, so saving it again replaces it.

Revision ID: 033_note_key
Revises: 032_run_stop_requested
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "033_note_key"
down_revision: Union[str, None] = "032_run_stop_requested"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column() -> bool:
    return any(column["name"] == "key" for column in sa.inspect(op.get_bind()).get_columns("memory_notes"))


def upgrade() -> None:
    if _has_column():
        return
    with op.batch_alter_table("memory_notes") as batch:
        batch.add_column(sa.Column("key", sa.String(200), nullable=True))


def downgrade() -> None:
    if not _has_column():
        return
    with op.batch_alter_table("memory_notes") as batch:
        batch.drop_column("key")
