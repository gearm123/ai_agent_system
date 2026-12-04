"""Onboarding wizard progress per company.

Revision ID: 043_onboarding
Revises: 042_extra_instructions
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "043_onboarding"
down_revision: Union[str, None] = "042_extra_instructions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("customer_configs", sa.Column("onboarding", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("customer_configs", "onboarding")
