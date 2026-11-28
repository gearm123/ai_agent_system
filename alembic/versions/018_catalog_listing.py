"""Listing fields on catalog rows.

Revision ID: 018_catalog_listing
Revises: 017_reminder_recurrence
Create Date: 2026-11-28
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "018_catalog_listing"
down_revision: Union[str, None] = "017_reminder_recurrence"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("source_items") as batch:
        batch.add_column(sa.Column("mime_type", sa.String(length=200), nullable=True))
        batch.add_column(sa.Column("size_bytes", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("source_items") as batch:
        batch.drop_column("size_bytes")
        batch.drop_column("mime_type")
