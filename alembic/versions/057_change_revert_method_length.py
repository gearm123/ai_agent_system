"""change_records.revert_method held 10 characters, too short for EXCEL_RESTORE and WORD_RESTORE_VERSION."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "057_change_revert_method_length"
down_revision: Union[str, None] = "056_microsoft_files"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("change_records") as table:
        table.alter_column("revert_method", existing_type=sa.String(10), type_=sa.String(40), existing_nullable=True)


def downgrade() -> None:
    with op.batch_alter_table("change_records") as table:
        table.alter_column("revert_method", existing_type=sa.String(40), type_=sa.String(10), existing_nullable=True)
