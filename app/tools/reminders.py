"""Reminders stored in the database. The worker sends them when they are due."""

from __future__ import annotations

import calendar
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.db.models import Conversation, CustomerConfig
from app.db.repositories import create_reminder, list_reminders


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="create_reminder",
        description="Save a reminder with a due time. due_at is an ISO date or datetime in the company's local time, without a UTC offset, for example 2026-12-01 or 2026-12-01T09:00:00. When due, the user gets the text as a notification. Set run_task to true only when the user asks for something to be done at that time, for example \"at 8:00 summarize my unread emails\".",
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "What to remember."},
                "due_at": {"type": "string", "description": "ISO date or datetime."},
                "recurrence": {
                    "type": "string",
                    "description": "Optional repeat: daily, weekly, or monthly.",
                    "enum": ["daily", "weekly", "monthly"],
                },
                "run_task": {
                    "type": "boolean",
                    "description": "Default false. True only when the user asks for something to be done at that time.",
                },
            },
            "required": ["text", "due_at"],
        },
        implementation=create_reminder_tool,
    ))
    registry.register(ToolSpec(
        name="list_reminders",
        description="List pending reminders for this agent.",
        parameters={"type": "object", "properties": {}},
        implementation=list_reminders_tool,
    ))


async def create_reminder_tool(
    ctx: ToolContext, text: str, due_at: str, recurrence: str | None = None, run_task: bool = False
) -> dict:
    zone = await company_zone(ctx.session, ctx.settings, ctx.customer_id)
    try:
        parsed = _parse_due(due_at, zone)
    except ValueError:
        return {"error": "due_at must be an ISO date or datetime."}
    rule = (recurrence or "").strip().lower() or None
    if rule not in {None, "daily", "weekly", "monthly"}:
        return {"error": "recurrence must be daily, weekly, or monthly."}
    reminder = await create_reminder(
        ctx.session,
        customer_id=ctx.customer_id,
        agent_name=ctx.agent_name,
        user_id=ctx.user_id,
        text=text,
        due_at=parsed,
        recurrence=rule,
        run_task=bool(run_task),
        conversation_id=await _user_conversation_id(ctx),
    )
    return {
        "id": reminder.id,
        "status": "pending",
        "due_at": _local_iso(reminder.due_at, zone),
        "text": reminder.text,
        "recurrence": rule,
    }


async def _user_conversation_id(ctx: ToolContext) -> str:
    """The chat the user sees: a delegated run's conversation points back to it."""
    current = ctx.conversation_id
    row = await ctx.session.get(Conversation, current)
    while row is not None and row.parent_conversation_id:
        current = row.parent_conversation_id
        row = await ctx.session.get(Conversation, current)
    return current


async def list_reminders_tool(ctx: ToolContext) -> dict:
    rows = await list_reminders(
        ctx.session,
        customer_id=ctx.customer_id,
        agent_name=ctx.agent_name,
        user_id=ctx.user_id,
        status="pending",
    )
    zone = await company_zone(ctx.session, ctx.settings, ctx.customer_id)
    return {
        "reminders": [
            {"id": row.id, "text": row.text, "due_at": _local_iso(row.due_at, zone), "status": row.status}
            for row in rows
        ]
    }


async def company_zone(session: AsyncSession, settings: Settings, customer_id: str) -> ZoneInfo:
    """The company's timezone, falling back to the TIMEZONE setting."""
    config = await session.get(CustomerConfig, customer_id)
    name = (config.timezone if config and config.timezone else "") or settings.timezone
    return ZoneInfo(name.strip() or "UTC")


def advance_due(due: datetime, recurrence: str, now: datetime, zone: tzinfo = timezone.utc) -> datetime:
    """Move a repeating reminder forward until its next due time is in the future."""
    if due.tzinfo is None:
        due = due.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    current = due.astimezone(zone)  # step in local time so the hour survives DST changes
    for _ in range(240):
        current = _step(current, recurrence)
        if current > now:
            return current.astimezone(timezone.utc)
    return current.astimezone(timezone.utc)


def _step(due: datetime, recurrence: str) -> datetime:
    if recurrence == "daily":
        return due + timedelta(days=1)
    if recurrence == "weekly":
        return due + timedelta(days=7)
    if recurrence == "monthly":
        month = due.month + 1
        year = due.year
        if month > 12:
            month = 1
            year += 1
        day = min(due.day, calendar.monthrange(year, month)[1])
        return due.replace(year=year, month=month, day=day)
    raise ValueError(f"Unknown recurrence '{recurrence}'.")


def _parse_due(value: str, zone: tzinfo) -> datetime:
    """Read a time without an offset as company local time and return it in UTC."""
    text = value.strip().replace("Z", "+00:00")
    if len(text) == 10:
        text = text + "T09:00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=zone)
    return parsed.astimezone(timezone.utc)


def _local_iso(value: datetime, zone: tzinfo) -> str:
    """Show a stored UTC time in company local time."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(zone).isoformat()
