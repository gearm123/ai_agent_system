"""Per company AI model. Existing companies get gemini-2.5-flash, so nothing changes for them.

Revision ID: 066_company_model
Revises: 065_usage_limit
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "066_company_model"
down_revision: Union[str, None] = "065_usage_limit"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("customers", sa.Column("ai_model", sa.String(80), nullable=False, server_default="gemini-2.5-flash"))


def downgrade() -> None:
    with op.batch_alter_table("customers") as batch:
        batch.drop_column("ai_model")
