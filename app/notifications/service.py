"""Queue a notification. The worker sends it and records each attempt."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Notification
from app.notifications.templates import render_template
from app.queue.jobs import NOTIFY, enqueue

CHANNELS = ("email", "whatsapp", "telegram", "in_app")


async def notify(
    session: AsyncSession,
    user: str,
    template: str,
    data: dict,
    channels: list[str],
    *,
    customer_id: str,
    conversation_id: str | None = None,
    commit: bool = True,
) -> list[Notification]:
    """Record one queued attempt per channel and hand the sends to the worker."""
    body = render_template(template, data)
    rows: list[Notification] = []
    for channel in channels:
        row = Notification(
            customer_id=customer_id,
            user_id=user or "",
            conversation_id=conversation_id,
            template=template,
            channel=channel,
            body=body,
            data=dict(data),
            status="queued",
            attempts=0,
        )
        if channel not in CHANNELS:
            row.status = "failed"
            row.error = f"Channel '{channel}' is not supported."
            row.attempts = 1
        session.add(row)
        rows.append(row)
    await session.flush()
    pending = [row.id for row in rows if row.status == "queued"]
    if pending:
        await enqueue(
            session,
            NOTIFY,
            {"notification_ids": pending},
            customer_id=customer_id,
            max_attempts=3,
            commit=False,
        )
    if commit:
        await session.commit()
        for row in rows:
            await session.refresh(row)
    return rows
