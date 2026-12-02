"""Personal access keys are limited to the endpoints marked for them.

Revision ID: 036_personal_keys
Revises: 035_thread_key
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "036_personal_keys"
down_revision: Union[str, None] = "035_thread_key"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column() -> bool:
    return any(column["name"] == "personal" for column in sa.inspect(op.get_bind()).get_columns("company_keys"))


def upgrade() -> None:
    if _has_column():
        return
    with op.batch_alter_table("company_keys") as batch:
        batch.add_column(sa.Column("personal", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    if not _has_column():
        return
    with op.batch_alter_table("company_keys") as batch:
        batch.drop_column("personal")
