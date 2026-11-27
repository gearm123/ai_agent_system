"""Company sources and the per-company knowledge index.

Revision ID: 005_knowledge
Revises: 004_passages
Create Date: 2026-11-27
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "005_knowledge"
down_revision: Union[str, None] = "004_passages"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SOURCES = ("drive", "email", "website", "records")


def upgrade() -> None:
    op.add_column("agents", sa.Column("data_sources", sa.JSON(), nullable=False, server_default="[]"))
    op.create_table(
        "customer_sources",
        sa.Column("customer_id", sa.String(length=100), nullable=False),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"]),
        sa.PrimaryKeyConstraint("customer_id", "source"),
    )
    op.create_table(
        "user_sources",
        sa.Column("user_id", sa.String(length=200), nullable=False),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "source"),
    )
    bind = op.get_bind()
    embedding = sa.JSON()
    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("customer_id", sa.String(length=100), nullable=False),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.Column("item_id", sa.String(length=200), nullable=False),
        sa.Column("item_name", sa.String(length=500), nullable=False),
        sa.Column("folder", sa.String(length=100), nullable=True),
        sa.Column("owner_id", sa.String(length=200), nullable=True),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding", embedding, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"]),
        sa.UniqueConstraint("customer_id", "source", "item_id", "chunk_index", name="uq_knowledge_chunk"),
    )
    op.create_index("ix_knowledge_chunks_customer_source", "knowledge_chunks", ["customer_id", "source"])
    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE knowledge_chunks ADD COLUMN embedding_vec vector(768)")
    customers = bind.execute(sa.text("SELECT id FROM customers")).fetchall()
    for (customer_id,) in customers:
        for source in SOURCES:
            bind.execute(
                sa.text("INSERT INTO customer_sources (customer_id, source) VALUES (:customer_id, :source)"),
                {"customer_id": customer_id, "source": source},
            )


def downgrade() -> None:
    op.drop_index("ix_knowledge_chunks_customer_source", table_name="knowledge_chunks")
    op.drop_table("knowledge_chunks")
    op.drop_table("user_sources")
    op.drop_table("customer_sources")
    op.drop_column("agents", "data_sources")
