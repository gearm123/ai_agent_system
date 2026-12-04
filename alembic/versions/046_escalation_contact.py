"""The visitor's contact details on a handoff.

Revision ID: 046_escalation_contact
Revises: 045_website_page_limit
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "046_escalation_contact"
down_revision: Union[str, None] = "045_website_page_limit"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("escalation_contact", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("conversations", "escalation_contact")
