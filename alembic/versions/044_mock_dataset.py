"""Which demo dataset a company's mock API serves.

Revision ID: 044_mock_dataset
Revises: 043_onboarding
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "044_mock_dataset"
down_revision: Union[str, None] = "043_onboarding"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "customer_configs",
        sa.Column("company_api_dataset", sa.String(40), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("customer_configs", "company_api_dataset")
