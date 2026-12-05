"""Why an approved draft could not be sent.

Revision ID: 052_draft_failure_reason
Revises: 051_match_thread
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "052_draft_failure_reason"
down_revision: Union[str, None] = "051_match_thread"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("drafts", sa.Column("failure_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("drafts", "failure_reason")
