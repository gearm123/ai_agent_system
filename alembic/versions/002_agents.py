"""Add the agents table and link each agent's rows to it.

Revision ID: 002_agents
Revises: 001_initial
Create Date: 2026-11-26
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import insert

from app.agents.loader import agent_table_rows

revision: str = "002_agents"
down_revision: Union[str, None] = "001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_AGENT_LINKS = (
    ("conversations", "fk_conversations_agent_name"),
    ("agent_runs", "fk_agent_runs_agent_name"),
    ("memory_notes", "fk_memory_notes_agent_name"),
    ("approvals", "fk_approvals_agent_name"),
    ("reminders", "fk_reminders_agent_name"),
)


def upgrade() -> None:
    op.create_table(
        "agents",
        sa.Column("name", sa.String(length=100), primary_key=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("tools", sa.JSON(), nullable=False),
        sa.Column("max_steps", sa.Integer(), nullable=False),
    )
    op.create_table(
        "users",
        sa.Column("id", sa.String(length=200), primary_key=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("role", sa.String(length=100), nullable=False),
        sa.Column("phone", sa.String(length=50), nullable=True),
        sa.Column("allowed_agents", sa.JSON(), nullable=False),
    )
    columns = ("name", "title", "model", "instructions", "tools", "max_steps")
    agents = sa.table("agents", *(sa.column(name, sa.JSON() if name == "tools" else None) for name in columns))
    rows = [{key: row[key] for key in columns} for row in agent_table_rows()]
    op.get_bind().execute(insert(agents), rows)
    for table_name, constraint_name in _AGENT_LINKS:
        with op.batch_alter_table(table_name) as batch:
            batch.create_foreign_key(constraint_name, "agents", ["agent_name"], ["name"])


def downgrade() -> None:
    for table_name, constraint_name in reversed(_AGENT_LINKS):
        with op.batch_alter_table(table_name) as batch:
            batch.drop_constraint(constraint_name, type_="foreignkey")
    op.drop_table("users")
    op.drop_table("agents")
