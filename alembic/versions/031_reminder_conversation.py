"""the conversation a reminder was created in

Revision ID: 031_reminder_conversation
Revises: 030_reminder_run_task
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "031_reminder_conversation"
down_revision: Union[str, None] = "030_reminder_run_task"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("reminders") as batch:
        batch.add_column(sa.Column("conversation_id", sa.String(length=36), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("reminders") as batch:
        batch.drop_column("conversation_id")
