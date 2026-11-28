"""Optional recurrence on reminders.

Revision ID: 017_reminder_recurrence
Revises: 016_source_catalog
Create Date: 2026-11-27
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "017_reminder_recurrence"
down_revision: Union[str, None] = "016_source_catalog"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("reminders") as batch:
        batch.add_column(sa.Column("recurrence", sa.String(length=20), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("reminders") as batch:
        batch.drop_column("recurrence")
