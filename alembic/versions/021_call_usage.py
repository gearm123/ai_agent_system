"""Store thinking and cached tokens for each Gemini call.

Revision ID: 021_call_usage
Revises: 020_prompt_snapshot
Create Date: 2026-11-29
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "021_call_usage"
down_revision: Union[str, None] = "020_prompt_snapshot"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("agent_runs") as batch:
        batch.add_column(sa.Column("thinking_tokens", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("cached_tokens", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("call_usage", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("agent_runs") as batch:
        batch.drop_column("call_usage")
        batch.drop_column("cached_tokens")
        batch.drop_column("thinking_tokens")
