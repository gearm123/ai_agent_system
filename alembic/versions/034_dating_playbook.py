"""The dating coach's playbook, one text per company.

Revision ID: 034_dating_playbook
Revises: 033_note_key
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "034_dating_playbook"
down_revision: Union[str, None] = "033_note_key"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column() -> bool:
    return any(column["name"] == "dating_playbook" for column in sa.inspect(op.get_bind()).get_columns("customer_configs"))


def upgrade() -> None:
    if _has_column():
        return
    with op.batch_alter_table("customer_configs") as batch:
        batch.add_column(sa.Column("dating_playbook", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    if not _has_column():
        return
    with op.batch_alter_table("customer_configs") as batch:
        batch.drop_column("dating_playbook")
