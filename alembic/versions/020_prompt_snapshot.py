"""Store a debug copy of the Gemini request on a run.

Revision ID: 020_prompt_snapshot
Revises: 019_drive_scope
Create Date: 2026-11-29
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "020_prompt_snapshot"
down_revision: Union[str, None] = "019_drive_scope"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("agent_runs") as batch:
        batch.add_column(sa.Column("prompt_snapshot", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("agent_runs") as batch:
        batch.drop_column("prompt_snapshot")
