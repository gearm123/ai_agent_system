"""Separate each company's data and record which agents that company can use.

Revision ID: 003_customers
Revises: 002_agents
Create Date: 2026-11-26
"""

from datetime import datetime, timezone
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import insert

from app.agents.loader import agent_table_rows
from app.db.models import CustomerAgent

revision: str = "003_customers"
down_revision: Union[str, None] = "002_agents"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The table as this migration made it, so columns added by later migrations are not inserted.
_CUSTOMERS = sa.table("customers", sa.column("id"), sa.column("name"), sa.column("created_at"))

_OWNED = ("conversations", "agent_runs", "memory_notes", "approvals", "reminders")


def upgrade() -> None:
    op.create_table(
        "customers",
        sa.Column("id", sa.String(length=100), primary_key=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "customer_agents",
        sa.Column("customer_id", sa.String(length=100), nullable=False),
        sa.Column("agent_name", sa.String(length=100), nullable=False),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"]),
        sa.ForeignKeyConstraint(["agent_name"], ["agents.name"]),
        sa.PrimaryKeyConstraint("customer_id", "agent_name"),
    )
    bind = op.get_bind()
    bind.execute(
        insert(_CUSTOMERS).values(id="local", name="Local", created_at=datetime.now(timezone.utc))
    )
    bind.execute(
        insert(CustomerAgent.__table__),
        [{"customer_id": "local", "agent_name": row["name"]} for row in agent_table_rows()],
    )
    for table_name in _OWNED:
        with op.batch_alter_table(table_name) as batch:
            batch.add_column(sa.Column("customer_id", sa.String(length=100), nullable=True))
        op.execute(sa.text(f"UPDATE {table_name} SET customer_id = 'local' WHERE customer_id IS NULL"))
        with op.batch_alter_table(table_name) as batch:
            batch.alter_column("customer_id", existing_type=sa.String(length=100), nullable=False)
            batch.create_index(f"ix_{table_name}_customer_id", ["customer_id"])
            batch.create_foreign_key(f"fk_{table_name}_customer_id", "customers", ["customer_id"], ["id"])
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("customer_id", sa.String(length=100), nullable=True))
        batch.create_index("ix_users_customer_id", ["customer_id"])
        batch.create_foreign_key("fk_users_customer_id", "customers", ["customer_id"], ["id"])


def downgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.drop_constraint("fk_users_customer_id", type_="foreignkey")
        batch.drop_index("ix_users_customer_id")
        batch.drop_column("customer_id")
    for table_name in reversed(_OWNED):
        with op.batch_alter_table(table_name) as batch:
            batch.drop_constraint(f"fk_{table_name}_customer_id", type_="foreignkey")
            batch.drop_index(f"ix_{table_name}_customer_id")
            batch.drop_column("customer_id")
    op.drop_table("customer_agents")
    op.drop_table("customers")
