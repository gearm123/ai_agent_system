"""Child conversations, parent runs, and the conversation an approval belongs to.

Revision ID: 013_orchestration
Revises: 012_connection_status
Create Date: 2026-11-27
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "013_orchestration"
down_revision: Union[str, None] = "012_connection_status"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("conversations") as batch:
        batch.add_column(sa.Column("parent_conversation_id", sa.String(length=36), nullable=True))
        batch.create_index("ix_conversations_parent", ["parent_conversation_id"])
        batch.create_foreign_key(
            "fk_conversations_parent",
            "conversations",
            ["parent_conversation_id"],
            ["id"],
        )
    with op.batch_alter_table("agent_runs") as batch:
        batch.add_column(sa.Column("parent_run_id", sa.String(length=36), nullable=True))
        batch.create_index("ix_agent_runs_parent_run_id", ["parent_run_id"])
        batch.create_foreign_key("fk_agent_runs_parent", "agent_runs", ["parent_run_id"], ["id"])
    with op.batch_alter_table("approvals") as batch:
        batch.add_column(sa.Column("parent_conversation_id", sa.String(length=36), nullable=True))
        batch.create_index("ix_approvals_parent_conversation_id", ["parent_conversation_id"])
        batch.create_foreign_key(
            "fk_approvals_parent_conversation",
            "conversations",
            ["parent_conversation_id"],
            ["id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("approvals") as batch:
        batch.drop_constraint("fk_approvals_parent_conversation", type_="foreignkey")
        batch.drop_index("ix_approvals_parent_conversation_id")
        batch.drop_column("parent_conversation_id")
    with op.batch_alter_table("agent_runs") as batch:
        batch.drop_constraint("fk_agent_runs_parent", type_="foreignkey")
        batch.drop_index("ix_agent_runs_parent_run_id")
        batch.drop_column("parent_run_id")
    with op.batch_alter_table("conversations") as batch:
        batch.drop_constraint("fk_conversations_parent", type_="foreignkey")
        batch.drop_index("ix_conversations_parent")
        batch.drop_column("parent_conversation_id")
