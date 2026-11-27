"""Connection status so a revoked sign-in is visible.

Revision ID: 012_connection_status
Revises: 011_handoff
Create Date: 2026-11-27
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "012_connection_status"
down_revision: Union[str, None] = "011_handoff"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "customer_connections",
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
    )


def downgrade() -> None:
    op.drop_column("customer_connections", "status")
