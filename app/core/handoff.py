"""Pass a conversation to a person, and keep the agent quiet while they have it."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import Conversation, Notification, User, utcnow
from app.db.repositories import add_message
from app.notifications.service import notify

HANDOFF_REPLY = "I've passed this to our team. Someone will reply here shortly."
NOTIFY_REPLY = "Thanks, a representative will contact you soon."
SUPPORT_ROLE = "support"
MANAGER_ROLE = "manager"
STAFF_ROLES = {SUPPORT_ROLE, MANAGER_ROLE, "admin"}

UNCLAIMED_SUPPORT_AFTER = timedelta(minutes=15)
UNCLAIMED_MANAGER_AFTER = timedelta(minutes=30)

def message_asks_for_a_person(text: str) -> bool:
    folded = text.casefold()
    if "נציג" in folded:
        return True
    scrubbed = re.sub(r"(?<!\w)human\s+resources(?!\w)", " ", folded)
    for phrase in ("human", "representative", "talk to someone"):
        if re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", scrubbed):
            return True
    return False


def delivery_channels(settings: Settings) -> list[str]:
    channels = ["in_app"]
    if settings.smtp_configured:
        channels.append("email")
    return channels


async def users_with_role(session: AsyncSession, customer_id: str, role: str) -> list[User]:
    result = await session.execute(
        select(User).where(User.customer_id == customer_id, User.role == role)
    )
    return list(result.scalars().all())


async def staff_member(session: AsyncSession, customer_id: str, user_id: str) -> User | None:
    user = await session.get(User, user_id)
    if user is None or user.customer_id != customer_id or user.role not in STAFF_ROLES:
        return None
    return user


def staff_may_open(conversation: Conversation) -> bool:
    """Support can open a thread the team was given, including after it returns or closes."""
    return conversation.handled_by != "agent" or conversation.escalated_at is not None


async def record_event(
    session: AsyncSession,
    conversation: Conversation,
    text: str,
    *,
    run_id: str | None = None,
) -> None:
    await add_message(
        session,
        conversation_id=conversation.id,
        run_id=run_id,
        role="user",
        type="event",
        content={"text": text},
    )


async def pass_to_team(
    session: AsyncSession,
    conversation: Conversation,
    *,
    reason: str,
    summary: str,
    settings: Settings,
    run_id: str | None = None,
) -> None:
    """Mark the thread for a person, record the event, and notify support."""
    if conversation.handled_by == "human":
        return
    conversation.handled_by = "human"
    conversation.assigned_to = None
    conversation.escalation_reason = reason.strip()
    conversation.escalation_summary = summary.strip()
    conversation.escalated_at = utcnow()
    await record_event(
        session,
        conversation,
        f"Passed to the team: {conversation.escalation_reason}",
        run_id=run_id,
    )
    people = await users_with_role(session, conversation.customer_id, SUPPORT_ROLE)
    await notify_people(
        session,
        people,
        "escalation",
        {
            "reason": conversation.escalation_reason or "",
            "summary": conversation.escalation_summary or "",
            "subject": "A customer needs a person",
        },
        settings,
        conversation,
    )


async def notify_waiting_staff(
    session: AsyncSession,
    conversation: Conversation,
    text: str,
    settings: Settings,
) -> None:
    """A new message arrived while a person owns the thread."""
    data = {
        "text": text,
        "reason": conversation.escalation_reason or "",
        "summary": conversation.escalation_summary or "",
        "subject": "New message while the team has this conversation",
    }
    if conversation.assigned_to:
        user = await session.get(User, conversation.assigned_to)
        if user is not None:
            await notify_people(session, [user], "handoff_message", data, settings, conversation)
            return
        await notify(
            session,
            conversation.assigned_to,
            "handoff_message",
            data,
            delivery_channels(settings),
            customer_id=conversation.customer_id,
            conversation_id=conversation.id,
        )
        return
    people = await users_with_role(session, conversation.customer_id, SUPPORT_ROLE)
    await notify_people(session, people, "handoff_message", data, settings, conversation)


async def notify_people(
    session: AsyncSession,
    people: list[User],
    template: str,
    data: dict,
    settings: Settings,
    conversation: Conversation,
) -> None:
    channels = delivery_channels(settings)
    for user in people:
        payload = dict(data)
        address = (user.phone or "").strip()
        if settings.smtp_configured and "@" in address:
            payload["email"] = address
        await notify(
            session,
            user.id,
            template,
            payload,
            channels,
            customer_id=conversation.customer_id,
            conversation_id=conversation.id,
        )


async def remind_unclaimed_handoffs(session: AsyncSession, settings: Settings) -> int:
    """Notify support again after 15 minutes, and managers after 30. Each fires once."""
    now = utcnow()
    result = await session.execute(
        select(Conversation).where(
            Conversation.handled_by == "human",
            Conversation.assigned_to.is_(None),
            Conversation.escalated_at.is_not(None),
        )
    )
    sent = 0
    for conversation in result.scalars():
        age = now - _aware(conversation.escalated_at)
        waiting = _waiting_label(age)
        payload = {
            "reason": conversation.escalation_reason or "",
            "summary": conversation.escalation_summary or "",
            "waiting": waiting,
            "subject": "A customer is still waiting",
        }
        if age >= UNCLAIMED_SUPPORT_AFTER:
            sent += await _notify_once(
                session,
                conversation,
                SUPPORT_ROLE,
                "escalation_unclaimed",
                payload,
                settings,
            )
        if age >= UNCLAIMED_MANAGER_AFTER:
            sent += await _notify_once(
                session,
                conversation,
                MANAGER_ROLE,
                "escalation_managers",
                payload,
                settings,
            )
    return sent


async def _notify_once(
    session: AsyncSession,
    conversation: Conversation,
    role: str,
    template: str,
    data: dict,
    settings: Settings,
) -> int:
    existing = await session.execute(
        select(Notification.id).where(
            Notification.conversation_id == conversation.id,
            Notification.template == template,
        ).limit(1)
    )
    if existing.first() is not None:
        return 0
    people = await users_with_role(session, conversation.customer_id, role)
    if not people:
        return 0
    await notify_people(session, people, template, data, settings, conversation)
    return 1


def _aware(value: datetime | None) -> datetime:
    if value is None:
        return utcnow()
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _waiting_label(age: timedelta) -> str:
    minutes = max(1, int(age.total_seconds() // 60))
    return f"{minutes} minutes"


def waiting_seconds(escalated_at: datetime | None, now: datetime | None = None) -> int:
    if escalated_at is None:
        return 0
    current = now or utcnow()
    return max(0, int((current - _aware(escalated_at)).total_seconds()))
