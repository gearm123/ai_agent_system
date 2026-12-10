"""WhatsApp coexistence: who the owner already knows, the answer rules and the sync state.

Revision ID: 077_whatsapp_contacts
Revises: 076_whatsapp_coexistence
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "077_whatsapp_contacts"
down_revision: Union[str, None] = "076_whatsapp_coexistence"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    for name in ("rules", "sync"):
        op.add_column("whatsapp_numbers", sa.Column(name, sa.JSON(), nullable=True))
    op.create_table(
        "whatsapp_contacts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(100), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("bot_id", sa.String(36), sa.ForeignKey("whatsapp_numbers.id"), nullable=False),
        sa.Column("phone", sa.String(40), nullable=False),
        sa.Column("name", sa.String(200), nullable=False, server_default=""),
        sa.Column("known", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("marked", sa.Boolean(), nullable=True),
        sa.Column("agent_off", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("owner_replied_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("bot_id", "phone", name="uq_whatsapp_contacts_bot_phone"),
    )
    op.create_index("ix_whatsapp_contacts_company_id", "whatsapp_contacts", ["company_id"])


def downgrade() -> None:
    op.drop_table("whatsapp_contacts")
    for name in ("sync", "rules"):
        op.drop_column("whatsapp_numbers", name)
