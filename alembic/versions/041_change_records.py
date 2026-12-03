"""Change log for executed writes, and the company API write-path mapping.

Revision ID: 041_change_records
Revises: 040_write_policy
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "041_change_records"
down_revision: Union[str, None] = "040_write_policy"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("customer_configs", sa.Column("company_api_write_paths", sa.JSON(), nullable=True))
    op.create_table(
        "change_records",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("company_id", sa.String(length=100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("run_id", sa.String(length=36), sa.ForeignKey("agent_runs.id"), nullable=True),
        sa.Column("conversation_id", sa.String(length=36), sa.ForeignKey("conversations.id"), nullable=False),
        sa.Column("tool", sa.String(length=100), nullable=False),
        sa.Column("method", sa.String(length=10), nullable=True),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("request_body", sa.JSON(), nullable=True),
        sa.Column("before", sa.JSON(), nullable=True),
        sa.Column("after", sa.JSON(), nullable=True),
        sa.Column("reversible", sa.Boolean(), nullable=False),
        sa.Column("revert_method", sa.String(length=10), nullable=True),
        sa.Column("revert_path", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    for column in ("company_id", "run_id", "conversation_id"):
        op.create_index(f"ix_change_records_{column}", "change_records", [column])


def downgrade() -> None:
    op.drop_table("change_records")
    op.drop_column("customer_configs", "company_api_write_paths")
