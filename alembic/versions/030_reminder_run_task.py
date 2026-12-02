"""reminders that run the agent

Revision ID: 030_reminder_run_task
Revises: 029_company_api_paths
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "030_reminder_run_task"
down_revision: Union[str, None] = "029_company_api_paths"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("reminders") as batch:
        batch.add_column(sa.Column("run_task", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("reminders") as batch:
        batch.drop_column("run_task")
