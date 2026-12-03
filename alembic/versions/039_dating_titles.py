"""Title existing dating threads "<her name> · <Platform>".

Revision ID: 039_dating_titles
Revises: 038_match_status
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "039_dating_titles"
down_revision: Union[str, None] = "038_match_status"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PLATFORMS = ("Tinder", "OkCupid", "Bumble")


def _title(thread_key: str, her_name: str) -> str | None:
    labels = thread_key.split("://", 1)[-1].split("/", 1)[0].lower().split(".")
    platform = next((name for name in PLATFORMS if name.lower() in labels), None)
    if not platform or not her_name.strip():
        return None
    suffix = f" · {platform}"
    return f"{her_name.strip()[:200 - len(suffix)]}{suffix}"


def upgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT d.conversation_id, d.thread_key, d.her_name, c.title FROM drafts d "
            "JOIN conversations c ON c.id = d.conversation_id "
            "WHERE c.agent_name = 'dating-coach' AND d.her_name <> '' "
            "ORDER BY d.created_at, d.id"
        )
    ).all()
    # The latest name wins. Only titles still equal to the thread key are replaced.
    titles = {}
    for conversation_id, thread_key, her_name, current in rows:
        title = _title(thread_key, her_name)
        if title and current == thread_key[:200]:
            titles[conversation_id] = title
    for conversation_id, title in titles.items():
        bind.execute(
            sa.text("UPDATE conversations SET title = :title WHERE id = :id"),
            {"title": title, "id": conversation_id},
        )


def downgrade() -> None:
    pass
