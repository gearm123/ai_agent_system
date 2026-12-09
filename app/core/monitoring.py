"""Read-only health numbers per company, computed from the existing tables."""

from __future__ import annotations

from datetime import timedelta, timezone

from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun, Conversation, GeminiCall, Message, SourceSync, SyncCost, utcnow

DAYS = 7


async def company_monitoring(session: AsyncSession) -> dict[str, dict]:
    """Numbers by company id. A company with no activity has no entry; use empty() for it."""
    since = utcnow() - timedelta(days=DAYS)
    found: dict[str, dict] = {}

    async def collect(name: str, query) -> None:
        for company_id, value in await session.execute(query):
            found.setdefault(company_id, empty())[name] = value

    messages = select(Conversation.customer_id).join(Message, Message.conversation_id == Conversation.id)
    await collect("last_activity", messages.add_columns(func.max(Message.created_at)).group_by(Conversation.customer_id))
    await collect(
        "conversations",
        messages.add_columns(func.count(distinct(Conversation.id)))
        .where(Conversation.parent_conversation_id.is_(None), Message.created_at >= since)
        .group_by(Conversation.customer_id),
    )
    for channel in ("telegram", "whatsapp", "messenger", "instagram"):
        await collect(
            channel,
            messages.add_columns(func.count(distinct(Conversation.id)))
            .where(Conversation.channel == channel, Message.created_at >= since)
            .group_by(Conversation.customer_id),
        )
    await collect(
        "handoffs",  # the same rows the inbox lists
        select(Conversation.customer_id, func.count()).where(Conversation.handled_by == "human")
        .group_by(Conversation.customer_id),
    )
    await collect(
        "failed_runs",
        select(AgentRun.customer_id, func.count()).where(AgentRun.status == "failed", AgentRun.started_at >= since)
        .group_by(AgentRun.customer_id),
    )
    await collect(
        "sync_errors",
        select(SourceSync.customer_id, func.count()).where(SourceSync.status.in_(("failed", "error")))
        .group_by(SourceSync.customer_id),
    )
    await collect(
        "cost",
        select(AgentRun.customer_id, func.sum(GeminiCall.cost)).join(GeminiCall, GeminiCall.run_id == AgentRun.id)
        .where(GeminiCall.started_at >= since).group_by(AgentRun.customer_id),
    )
    await collect(
        "sync_cost",  # syncing and indexing, outside the usage limit
        select(SyncCost.customer_id, func.sum(SyncCost.cost)).where(SyncCost.started_at >= since)
        .group_by(SyncCost.customer_id),
    )
    # Notify-mode requests stay with the agent but wait in the Inbox until settled.
    follow_ups = await session.execute(
        select(Conversation.customer_id, Conversation.escalation_contact).where(
            Conversation.handled_by == "agent", Conversation.escalation_contact.is_not(None)
        )
    )
    for company_id, contact in follow_ups:
        if (contact or {}).get("follow_up"):
            found.setdefault(company_id, empty())["handoffs"] += 1
    for row in found.values():
        last = row["last_activity"]
        if last is not None:
            row["last_activity"] = (last if last.tzinfo else last.replace(tzinfo=timezone.utc)).isoformat()
        row["cost"] = round(row["cost"] or 0, 6)
        row["sync_cost"] = round(row["sync_cost"] or 0, 6)
    return found


def empty() -> dict:
    return {"last_activity": None, "conversations": 0, "telegram": 0, "whatsapp": 0, "messenger": 0, "instagram": 0, "handoffs": 0, "failed_runs": 0, "sync_errors": 0, "cost": 0, "sync_cost": 0}
