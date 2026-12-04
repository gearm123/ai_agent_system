"""A page limit for the website source, and how many pages its sitemap lists.

Revision ID: 045_website_page_limit
Revises: 044_mock_dataset
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "045_website_page_limit"
down_revision: Union[str, None] = "044_mock_dataset"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("customer_sources", sa.Column("page_limit", sa.Integer(), nullable=True))
    op.add_column("source_syncs", sa.Column("sitemap_pages", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("source_syncs", "sitemap_pages")
    op.drop_column("customer_sources", "page_limit")
