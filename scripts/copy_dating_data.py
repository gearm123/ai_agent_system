"""Copy one company's dating-coach data from the local SQLite file to another database.

    python -m scripts.copy_dating_data --dry-run      (with DATABASE_URL set to the target)
    python -m scripts.copy_dating_data

It only adds rows that are missing and never changes one the target already has (an empty playbook
is filled in), so running it again is safe and work done on the target is kept. A draft that was
approved but not sent arrives as "check", so that it is not sent without being approved again.
The target must already have the schema (the deployed app runs its migrations on start).
Access keys are not copied.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.agents.loader import agent_table_rows
from app.config import get_settings, normalize_database_url
from app.db.models import (
    Agent, Conversation, Customer, CustomerAgent, CustomerConfig, Draft, MemoryNote, Message, SkippedChat, User,
)

AGENT = "dating-coach"
LOCAL = Path(__file__).resolve().parents[1] / "bot_system.db"


def _engine(url: str):
    # Plain engines: psycopg's async mode does not run on Windows' default event loop.
    return create_engine(normalize_database_url(url).replace("+aiosqlite", ""))


def _values(row) -> dict:
    """The row's columns. SQLite gives times back without a zone; they were saved as UTC."""
    values = {column.key: getattr(row, column.key) for column in type(row).__mapper__.column_attrs}
    for key, value in values.items():
        if isinstance(value, datetime) and value.tzinfo is None:
            values[key] = value.replace(tzinfo=timezone.utc)
    return values


def copy(source: Session, target: Session, company: str) -> Counter:
    """Add what the target lacks. The caller commits, or rolls back for a dry run."""
    added: Counter = Counter()

    def rows(model, *where):
        return source.scalars(select(model).where(*where)).all()

    def add(table, label: str, /, **values) -> None:
        target.add(table(**values))
        target.flush()
        added[label] += 1

    customer = source.get(Customer, company)
    if customer is None:
        raise SystemExit(f"The source database has no company {company}.")
    if target.get(Customer, company) is None:
        add(Customer, "companies", **_values(customer))
    if target.get(Agent, AGENT) is None:
        add(Agent, "agents", **next(row for row in agent_table_rows() if row["name"] == AGENT))
    if target.get(CustomerAgent, {"customer_id": company, "agent_name": AGENT}) is None:
        add(CustomerAgent, "dating coach enabled", customer_id=company, agent_name=AGENT)

    owners: dict[str, str] = {}  # local user id -> target user id
    for user in rows(User, User.customer_id == company):
        same_email = None
        if user.email:
            same_email = target.scalars(
                select(User).where(User.customer_id == company, func.lower(User.email) == user.email.lower())
            ).first()
        found = same_email or target.get(User, user.id)
        if found is None:
            add(User, "users", **{**_values(user), "last_company_id": None})
        elif found.customer_id != company:
            raise SystemExit(f"User id {user.id} belongs to another company on the target.")
        owners[user.id] = found.id if found else user.id

    def owner(user_id):
        return owners.get(user_id, user_id)

    config = source.get(CustomerConfig, company)
    if config is not None and config.dating_playbook:
        there = target.get(CustomerConfig, company)
        if there is None:
            add(CustomerConfig, "playbook", customer_id=company, dating_playbook=config.dating_playbook)
        elif not there.dating_playbook:
            there.dating_playbook = config.dating_playbook
            added["playbook"] += 1

    for note in rows(MemoryNote, MemoryNote.customer_id == company, MemoryNote.agent_name == AGENT):
        if target.get(MemoryNote, note.id) is not None:
            continue
        user_id = owner(note.user_id)
        if note.key and note.active and target.scalars(select(MemoryNote.id).where(
            MemoryNote.customer_id == company, MemoryNote.agent_name == AGENT, MemoryNote.user_id == user_id,
            MemoryNote.active.is_(True), func.lower(MemoryNote.key) == note.key.lower(),
        )).first():
            continue
        add(MemoryNote, "notes", **{**_values(note), "user_id": user_id})

    threads: dict[str, str] = {}  # local conversation id -> target conversation id
    for chat in rows(Conversation, Conversation.customer_id == company, Conversation.agent_name == AGENT):
        user_id = owner(chat.user_id)
        found = target.get(Conversation, chat.id)
        if found is None and chat.thread_key:
            found = target.scalars(select(Conversation).where(
                Conversation.customer_id == company, Conversation.user_id == user_id,
                Conversation.thread_key == chat.thread_key,
            )).first()
        if found is not None:
            threads[chat.id] = found.id
            continue
        # Links to runs, visitors and parent chats are not dating data and are left behind.
        add(Conversation, "conversations", **{
            **_values(chat), "user_id": user_id,
            "parent_conversation_id": None, "contact_id": None, "contact_session_id": None,
        })
        threads[chat.id] = chat.id
        for message in rows(Message, Message.conversation_id == chat.id):
            add(Message, "messages", **{**_values(message), "run_id": None})

    for draft in rows(Draft, Draft.company_id == company):
        if target.get(Draft, draft.id) is not None or draft.conversation_id not in threads:
            continue
        values = {**_values(draft), "user_id": owner(draft.user_id), "conversation_id": threads[draft.conversation_id]}
        if draft.status in ("approved", "sending"):
            values.update(status="check", failure_reason="Copied before it was sent. Check the chat, then retry.")
            added["drafts set to check"] += 1
        add(Draft, "drafts", **values)

    for chat in rows(SkippedChat, SkippedChat.company_id == company):
        user_id = owner(chat.user_id)
        if target.get(SkippedChat, chat.id) is not None or target.scalars(select(SkippedChat.id).where(
            SkippedChat.company_id == company, SkippedChat.user_id == user_id, SkippedChat.thread_key == chat.thread_key,
        )).first():
            continue
        add(SkippedChat, "skipped chats", **{**_values(chat), "user_id": user_id})
    target.flush()
    return added


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--source", default=str(LOCAL), help="the local SQLite file")
    parser.add_argument("--company", default=get_settings().dating_company_id)
    parser.add_argument("--dry-run", action="store_true", help="report what would be added and write nothing")
    args = parser.parse_args(argv)
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        sys.exit("Set DATABASE_URL to the target database.")
    path = Path(args.source).resolve()
    if not path.is_file():
        sys.exit(f"No source database at {path}.")
    source_engine = _engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    target_engine = _engine(url)
    if target_engine.url.database and Path(target_engine.url.database).resolve() == path:
        sys.exit("DATABASE_URL is the source database itself.")
    try:
        with Session(source_engine) as source, Session(target_engine, autoflush=False) as target:
            added = copy(source, target, args.company)
            target.rollback() if args.dry_run else target.commit()
    finally:
        source_engine.dispose()
        target_engine.dispose()
    print("Dry run, nothing was written. Would add:" if args.dry_run else "Added:")
    for label, count in added.items():
        print(f"  {label}: {count}")
    if not added:
        print("  nothing")


if __name__ == "__main__":
    main()
