"""Persist a rotated refresh token, and record when a sign-in must be repeated."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies import current_company, seal_token
from app.config import Settings
from app.db.models import CustomerConnection, User, utcnow
from app.notifications.service import notify

RECONNECT = "needs_reconnect"
_ADMIN_ROLES = ("admin", "manager")
_LABELS = {"google": "Google", "microsoft": "Microsoft"}


async def flush_connection_events(session: AsyncSession, settings: Settings) -> None:
    company = current_company.get()
    if company is None:
        return
    rotations = dict(company.pending_rotations)
    reconnects = set(company.pending_reconnects)
    company.pending_rotations.clear()
    company.pending_reconnects.clear()
    changed = False
    for platform, token in rotations.items():
        row = await session.get(CustomerConnection, (company.customer_id, platform))
        if row is None:
            continue
        row.refresh_token = seal_token(settings, token)
        row.status = "active"
        row.updated_at = utcnow()
        changed = True
    if changed:
        await session.commit()
    for platform in reconnects:
        await _mark_reconnect(session, settings, company.customer_id, platform)


async def _mark_reconnect(
    session: AsyncSession,
    settings: Settings,
    customer_id: str,
    platform: str,
) -> None:
    row = await session.get(CustomerConnection, (customer_id, platform))
    if row is None or row.status == RECONNECT:
        return
    row.status = RECONNECT
    row.updated_at = utcnow()
    label = _LABELS.get(platform, platform)
    result = await session.execute(
        select(User).where(User.customer_id == customer_id, User.role.in_(_ADMIN_ROLES))
    )
    people = list(result.scalars().all())
    channels = ["in_app"]
    if settings.smtp_configured:
        channels.append("email")
    for user in people:
        data = {"platform": label, "subject": f"Reconnect {label}"}
        address = (user.phone or "").strip()
        if settings.smtp_configured and "@" in address:
            data["email"] = address
        await notify(
            session,
            user.id,
            "connection_needs_reconnect",
            data,
            channels,
            customer_id=customer_id,
            commit=False,
        )
    await session.commit()
