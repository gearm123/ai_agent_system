"""Store the compacted history text sent with each Gemini call.

Revision ID: 023_compacted_history
Revises: 022_run_review
Create Date: 2026-11-30
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "023_compacted_history"
down_revision: Union[str, None] = "022_run_review"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("gemini_calls") as batch:
        batch.add_column(sa.Column("compacted_history", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("gemini_calls") as batch:
        batch.drop_column("compacted_history")
