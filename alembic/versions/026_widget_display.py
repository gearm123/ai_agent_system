"""Add display settings to widgets: mode, auto open, teaser and launcher label.

Revision ID: 026_widget_display
Revises: 025_widget_customer_signin
Create Date: 2026-12-01
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "026_widget_display"
down_revision: Union[str, None] = "025_widget_customer_signin"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("widgets") as batch:
        batch.add_column(sa.Column("display_mode", sa.String(length=16), nullable=False, server_default="bubble"))
        batch.add_column(sa.Column("auto_open", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("auto_open_delay", sa.Integer(), nullable=False, server_default="5"))
        batch.add_column(sa.Column("teaser_text", sa.String(length=120), nullable=False, server_default=""))
        batch.add_column(sa.Column("launcher_label", sa.String(length=30), nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("widgets") as batch:
        batch.drop_column("launcher_label")
        batch.drop_column("teaser_text")
        batch.drop_column("auto_open_delay")
        batch.drop_column("auto_open")
        batch.drop_column("display_mode")
