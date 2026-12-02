"""company api allowed paths

Revision ID: 029_company_api_paths
Revises: 028_embed_agent
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "029_company_api_paths"
down_revision: Union[str, None] = "028_embed_agent"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("customer_configs") as batch:
        batch.add_column(sa.Column("company_api_paths", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("customer_configs") as batch:
        batch.drop_column("company_api_paths")
