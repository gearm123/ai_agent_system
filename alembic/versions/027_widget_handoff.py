"""Add a human-handoff mode to widgets: hand to the team, or notify a person by email.

Revision ID: 027_widget_handoff
Revises: 026_widget_display
Create Date: 2026-12-02
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "027_widget_handoff"
down_revision: Union[str, None] = "026_widget_display"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("widgets") as batch:
        batch.add_column(sa.Column("handoff_mode", sa.String(length=16), nullable=False, server_default="team"))
        batch.add_column(sa.Column("handoff_email", sa.String(length=320), nullable=False, server_default=""))
        batch.add_column(sa.Column("handoff_whatsapp", sa.String(length=40), nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("widgets") as batch:
        batch.drop_column("handoff_whatsapp")
        batch.drop_column("handoff_email")
        batch.drop_column("handoff_mode")
