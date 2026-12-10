"""WhatsApp numbers shared with the WhatsApp Business app: whether the agent answers, and whether the link was removed.

Revision ID: 076_whatsapp_coexistence
Revises: 075_voice_transfer
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "076_whatsapp_coexistence"
down_revision: Union[str, None] = "075_voice_transfer"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    for name, default in (("coexistence", sa.false()), ("answers", sa.true()), ("removed", sa.false())):
        op.add_column("whatsapp_numbers", sa.Column(name, sa.Boolean(), nullable=False, server_default=default))


def downgrade() -> None:
    for name in ("removed", "answers", "coexistence"):
        op.drop_column("whatsapp_numbers", name)
