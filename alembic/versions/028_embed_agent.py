"""embed agent per company, embedded flag on staff sessions

Revision ID: 028_embed_agent
Revises: 027_widget_handoff
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "028_embed_agent"
down_revision: Union[str, None] = "027_widget_handoff"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("customer_configs") as batch:
        batch.add_column(sa.Column("embed_agent", sa.String(length=100), nullable=False, server_default=""))
    with op.batch_alter_table("staff_sessions") as batch:
        batch.add_column(sa.Column("embedded", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("staff_sessions") as batch:
        batch.drop_column("embedded")
    with op.batch_alter_table("customer_configs") as batch:
        batch.drop_column("embed_agent")
