"""Cron schedules owned by the worker."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from croniter import croniter
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import Customer, CustomerConfig, Schedule, SourceSync, utcnow
from app.queue.jobs import RESUME_RUN, SYNC_KNOWLEDGE, enqueue


def interval_cron(minutes: int) -> str:
    if minutes >= 60 and minutes % 60 == 0:
        hours = minutes // 60
        if hours == 1:
            return "0 * * * *"
        return f"0 */{hours} * * *"
    step = minutes if 0 < minutes < 60 and 60 % minutes == 0 else max(1, min(minutes, 59))
    return f"*/{step} * * * *"


def next_cron(expression: str, timezone_name: str, after: datetime) -> datetime:
    zone = _zone(timezone_name)
    base = after.astimezone(zone) if after.tzinfo else after.replace(tzinfo=timezone.utc).astimezone(zone)
    nxt = croniter(expression, base).get_next(datetime)
    if nxt.tzinfo is None:
        nxt = nxt.replace(tzinfo=zone)
    return nxt.astimezone(timezone.utc)


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo((name or "").strip() or "UTC")
    except Exception:
        return ZoneInfo("UTC")


async def ensure_sync_schedules(session: AsyncSession, settings: Settings) -> None:
    """Give each company a knowledge-sync schedule when the server interval is on."""
    if settings.knowledge_sync_minutes <= 0:
        return
    expression = interval_cron(settings.knowledge_sync_minutes)
    customers = list((await session.execute(select(Customer.id))).scalars().all())
    existing = set(
        (await session.execute(select(Schedule.customer_id).where(Schedule.job_kind == SYNC_KNOWLEDGE))).scalars().all()
    )
    now = utcnow()
    added = False
    for customer_id in customers:
        if customer_id in existing:
            continue
        config = await session.get(CustomerConfig, customer_id)
        zone = (config.timezone if config and config.timezone else "") or settings.timezone
        session.add(
            Schedule(
                customer_id=customer_id,
                job_kind=SYNC_KNOWLEDGE,
                cron=expression,
                timezone=zone,
                task=None,
                enabled=True,
                next_run_at=next_cron(expression, zone, now),
            )
        )
        added = True
    if added:
        await session.commit()


async def enqueue_due_schedules(session: AsyncSession, settings: Settings) -> None:
    now = utcnow()
    result = await session.execute(select(Schedule).where(Schedule.enabled.is_(True)))
    due = []
    for row in result.scalars():
        when = row.next_run_at
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if when <= now:
            due.append(row)
    if not due:
        return
    changed = False
    for row in due:
        following = next_cron(row.cron, row.timezone, now)
        updated = await session.execute(
            update(Schedule)
            .where(Schedule.id == row.id, Schedule.next_run_at == row.next_run_at)
            .values(last_run_at=now, next_run_at=following)
        )
        if updated.rowcount != 1:
            continue
        changed = True
        if row.job_kind == SYNC_KNOWLEDGE:
            await _scheduled_sync(session, settings, row.customer_id)
        elif row.agent_name:
            await enqueue(
                session,
                RESUME_RUN,
                {
                    "customer_id": row.customer_id,
                    "agent_name": row.agent_name,
                    "conversation_id": None,
                    "user_id": None,
                    "message": row.task or f"Scheduled run for {row.agent_name}.",
                },
                customer_id=row.customer_id,
                max_attempts=1,
                commit=False,
            )
    if changed:
        await session.commit()


async def _scheduled_sync(session: AsyncSession, settings: Settings, customer_id: str) -> None:
    """Queue the company's sources that are set up. The others are skipped, not failed."""
    from app.companies import load_company
    from app.db.repositories import customer_source_names
    from app.knowledge.sync import setup_hints
    from app.knowledge.trigger import request_sync

    names = list(await customer_source_names(session, customer_id) or [])
    hints = setup_hints(settings, await load_company(session, settings, customer_id), names)
    for source, hint in hints.items():
        row = await session.get(SourceSync, (customer_id, source))
        if row is not None and row.status not in ("pending", "running"):
            # An earlier failure no longer counts as a sync error.
            row.status = "not_set_up"
            row.error = hint
    await request_sync(session, customer_id, [name for name in names if name not in hints], commit=False)
