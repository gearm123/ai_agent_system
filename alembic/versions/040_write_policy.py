"""Per-company write approval policy.

Revision ID: 040_write_policy
Revises: 039_dating_titles
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "040_write_policy"
down_revision: Union[str, None] = "039_dating_titles"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("customer_configs", sa.Column("write_policy", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("customer_configs", "write_policy")
