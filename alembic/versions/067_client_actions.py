"""Actions a run asks the Office task pane to carry out in the open document.

Revision ID: 067_client_actions
Revises: 066_company_model
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "067_client_actions"
down_revision: Union[str, None] = "066_company_model"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "client_actions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("run_id", sa.String(36), nullable=True),
        sa.Column("conversation_id", sa.String(36), nullable=False),
        sa.Column("session_id", sa.String(36), nullable=False),
        sa.Column("approval_id", sa.String(36), nullable=True),
        sa.Column("tool", sa.String(100), nullable=False),
        sa.Column("args", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_client_actions_conversation_id", "client_actions", ["conversation_id"])


def downgrade() -> None:
    op.drop_table("client_actions")
