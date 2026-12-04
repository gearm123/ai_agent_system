"""The company a platform admin last selected.

Revision ID: 047_last_company
Revises: 046_escalation_contact
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "047_last_company"
down_revision: Union[str, None] = "046_escalation_contact"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("last_company_id", sa.String(length=100), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "last_company_id")
