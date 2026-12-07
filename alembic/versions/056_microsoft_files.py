"""OneDrive and SharePoint: folder limits per company, and the delta state of the file sync."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "056_microsoft_files"
down_revision: Union[str, None] = "055_draft_approved_text"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "customer_configs",
        sa.Column("microsoft_folders_json", sa.Text(), nullable=False, server_default="{}"),
    )
    op.add_column("source_syncs", sa.Column("delta_state", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("source_syncs", "delta_state")
    op.drop_column("customer_configs", "microsoft_folders_json")
