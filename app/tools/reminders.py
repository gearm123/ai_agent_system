"""Reminders stored in the database. The worker sends them when they are due."""

from __future__ import annotations

from datetime import datetime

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


async def create_reminder_tool(ctx: ToolContext, text: str, due_at: str) -> dict:
    try:
        parsed = _parse_due(due_at)
    except ValueError:
        return {"error": "due_at must be an ISO date or datetime."}
    reminder = await create_reminder(
        ctx.session,
        customer_id=ctx.customer_id,
        agent_name=ctx.agent_name,
        user_id=ctx.user_id,
        text=text,
        due_at=parsed,
    )
    return {"id": reminder.id, "status": "pending", "due_at": reminder.due_at.isoformat(), "text": reminder.text}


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


def _parse_due(value: str) -> datetime:
    text = value.strip().replace("Z", "+00:00")
    if len(text) == 10:
        text = text + "T09:00:00+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        from datetime import timezone

        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed
