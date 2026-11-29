"""Explicit Drive scope on a company.

Revision ID: 019_drive_scope
Revises: 018_catalog_listing
Create Date: 2026-11-29
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "019_drive_scope"
down_revision: Union[str, None] = "018_catalog_listing"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("customer_configs") as batch:
        batch.add_column(sa.Column("drive_scope", sa.String(length=20), nullable=False, server_default="selected"))


def downgrade() -> None:
    with op.batch_alter_table("customer_configs") as batch:
        batch.drop_column("drive_scope")
