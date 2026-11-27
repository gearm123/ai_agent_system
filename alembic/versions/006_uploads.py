"""Uploads source, and dates stored beside each knowledge chunk.

Revision ID: 006_uploads
Revises: 005_knowledge
Create Date: 2026-11-27
"""

import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "006_uploads"
down_revision: Union[str, None] = "005_knowledge"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("knowledge_chunks", sa.Column("item_date", sa.String(length=40), nullable=True))
    op.add_column("knowledge_chunks", sa.Column("item_type", sa.String(length=50), nullable=True))
    op.add_column("knowledge_chunks", sa.Column("author", sa.String(length=200), nullable=True))
    op.create_table(
        "uploaded_items",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("customer_id", sa.String(length=100), nullable=False),
        sa.Column("name", sa.String(length=500), nullable=False),
        sa.Column("item_type", sa.String(length=50), nullable=True),
        sa.Column("parent", sa.String(length=200), nullable=True),
        sa.Column("author", sa.String(length=200), nullable=True),
        sa.Column("item_date", sa.String(length=40), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"]),
    )
    op.create_index("ix_uploaded_items_customer", "uploaded_items", ["customer_id"])
    bind = op.get_bind()
    bind.execute(sa.text("UPDATE customer_sources SET source = 'uploads' WHERE source = 'records'"))
    rows = bind.execute(sa.text("SELECT name, data_sources FROM agents")).fetchall()
    for name, raw in rows:
        data = raw if isinstance(raw, list) else json.loads(raw or "[]")
        updated = ["uploads" if source == "records" else source for source in data]
        bind.execute(
            sa.text("UPDATE agents SET data_sources = :data WHERE name = :name"),
            {"data": json.dumps(updated), "name": name},
        )


def downgrade() -> None:
    op.drop_index("ix_uploaded_items_customer", table_name="uploaded_items")
    op.drop_table("uploaded_items")
    op.drop_column("knowledge_chunks", "author")
    op.drop_column("knowledge_chunks", "item_type")
    op.drop_column("knowledge_chunks", "item_date")
