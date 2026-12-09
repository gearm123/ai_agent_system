"""SQL database connections: a row limit per connection. Existing rows keep the default and stay as they are.

Revision ID: 062_sql_connections
Revises: 061_graphql_connections
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "062_sql_connections"
down_revision: Union[str, None] = "061_graphql_connections"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("company_api_connections") as batch:
        batch.add_column(sa.Column("row_limit", sa.Integer(), nullable=False, server_default="200"))


def downgrade() -> None:
    with op.batch_alter_table("company_api_connections") as batch:
        batch.drop_column("row_limit")
