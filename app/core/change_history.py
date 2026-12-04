"""A company's change log, for the people who oversee it."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.changes import summarize_change
from app.db.models import AgentRun, ChangeRecord, Contact, Conversation, CustomerConfig, Message, User

PAGE_SIZE = 50


async def _by_id(session: AsyncSession, model: type, ids: set) -> dict:
    wanted = {item for item in ids if item}
    if not wanted:
        return {}
    return {row.id: row for row in (await session.execute(select(model).where(model.id.in_(wanted)))).scalars()}


async def change_history(
    session: AsyncSession,
    company_id: str,
    *,
    status: str = "",
    start: datetime | None = None,
    end: datetime | None = None,
    page: int = 1,
) -> dict[str, Any]:
    """One page, newest first. Each item carries the chat message that accepts or rejects it, if there is one."""
    where = [ChangeRecord.company_id == company_id]
    if status:
        where.append(ChangeRecord.status == status)
    if start:
        where.append(ChangeRecord.created_at >= start)
    if end:
        where.append(ChangeRecord.created_at <= end)
    total = (await session.execute(select(func.count()).select_from(ChangeRecord).where(*where))).scalar_one()
    query = (
        select(ChangeRecord).where(*where)
        .order_by(ChangeRecord.created_at.desc(), ChangeRecord.id.desc())
        .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
    )
    rows = list((await session.execute(query)).scalars())
    chats = await _by_id(session, Conversation, {row.conversation_id for row in rows})
    chats.update(await _by_id(session, Conversation, {chat.parent_conversation_id for chat in chats.values()}))
    cards: dict[str, Message] = {}
    if chats:
        found = await session.execute(select(Message).where(Message.type == "changes", Message.conversation_id.in_(list(chats))))
        for message in found.scalars():
            for item in (message.content or {}).get("items") or []:
                cards[item.get("id")] = message
    runs = await _by_id(session, AgentRun, {row.run_id for row in rows})
    people = await _by_id(session, User, {chat.user_id for chat in chats.values()})
    visitors = await _by_id(session, Contact, {chat.contact_id for chat in chats.values()})
    company = await session.get(CustomerConfig, company_id)
    items = []
    for row in rows:
        card = cards.get(row.id)
        own = chats[row.conversation_id]
        chat = chats[card.conversation_id] if card else chats.get(own.parent_conversation_id or "", own)
        person = people.get(chat.user_id) or visitors.get(chat.contact_id)
        run = runs.get(row.run_id)
        content = (card.content or {}) if card else {}
        open_card = card is not None and not content.get("decision")
        items.append({
            "id": row.id,
            "created_at": row.created_at.isoformat() if row.created_at else "",
            "user": person.name if person else "",
            "agent": run.agent_name if run else own.agent_name,
            "tool": row.tool,
            "target": row.path,
            "summary": summarize_change(row, company),
            "status": row.status,
            "reversible": row.reversible,
            "conversation": chat,
            "message_id": card.id if open_card and row.status == "applied" and row.reversible else None,
            "group_size": len(content.get("items") or []),
        })
    return {"items": items, "total": total, "page": page, "page_size": PAGE_SIZE}
