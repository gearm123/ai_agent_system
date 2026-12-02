"""a user can ask a running agent run to stop

Revision ID: 032_run_stop_requested
Revises: 031_reminder_conversation
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "032_run_stop_requested"
down_revision: Union[str, None] = "031_reminder_conversation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column() -> bool:
    return any(column["name"] == "stop_requested" for column in sa.inspect(op.get_bind()).get_columns("agent_runs"))


def upgrade() -> None:
    if _has_column():  # some local databases already have it
        return
    with op.batch_alter_table("agent_runs") as batch:
        batch.add_column(sa.Column("stop_requested", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    if not _has_column():
        return
    with op.batch_alter_table("agent_runs") as batch:
        batch.drop_column("stop_requested")
