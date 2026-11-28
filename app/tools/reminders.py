"""Reminders stored in the database. The worker sends them when they are due."""

from __future__ import annotations

import calendar
from datetime import datetime, timedelta

from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.db.repositories import create_reminder, list_reminders


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="create_reminder",
        description="Save a reminder with a due time. due_at is an ISO date or datetime, for example 2026-12-01 or 2026-12-01T09:00:00.",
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


async def create_reminder_tool(ctx: ToolContext, text: str, due_at: str, recurrence: str | None = None) -> dict:
    try:
        parsed = _parse_due(due_at)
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
    )
    return {
        "id": reminder.id,
        "status": "pending",
        "due_at": reminder.due_at.isoformat(),
        "text": reminder.text,
        "recurrence": rule,
    }


async def list_reminders_tool(ctx: ToolContext) -> dict:
    rows = await list_reminders(
        ctx.session,
        customer_id=ctx.customer_id,
        agent_name=ctx.agent_name,
        user_id=ctx.user_id,
        status="pending",
    )
    return {
        "reminders": [
            {"id": row.id, "text": row.text, "due_at": row.due_at.isoformat(), "status": row.status}
            for row in rows
        ]
    }


def advance_due(due: datetime, recurrence: str, now: datetime) -> datetime:
    """Move a repeating reminder forward until its next due time is in the future."""
    from datetime import timezone

    if due.tzinfo is None:
        due = due.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    current = due
    for _ in range(240):
        current = _step(current, recurrence)
        if current > now:
            return current
    return current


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


def _parse_due(value: str) -> datetime:
    text = value.strip().replace("Z", "+00:00")
    if len(text) == 10:
        text = text + "T09:00:00+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        from datetime import timezone

        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed
