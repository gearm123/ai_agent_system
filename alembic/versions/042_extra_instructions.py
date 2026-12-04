"""Per-company extra instructions for every agent.

Revision ID: 042_extra_instructions
Revises: 041_change_records
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "042_extra_instructions"
down_revision: Union[str, None] = "041_change_records"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("customer_configs", sa.Column("extra_instructions", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("customer_configs", "extra_instructions")
