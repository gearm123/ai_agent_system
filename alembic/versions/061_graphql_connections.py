"""GraphQL Company API connections: a type per connection and root-field allow-lists.

Every existing connection stays REST.

Revision ID: 061_graphql_connections
Revises: 060_api_connections
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "061_graphql_connections"
down_revision: Union[str, None] = "060_api_connections"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("company_api_connections") as batch:
        batch.add_column(sa.Column("kind", sa.String(length=10), nullable=False, server_default="rest"))
        batch.add_column(sa.Column("query_fields", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("mutation_fields", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("company_api_connections") as batch:
        batch.drop_column("mutation_fields")
        batch.drop_column("query_fields")
        batch.drop_column("kind")
