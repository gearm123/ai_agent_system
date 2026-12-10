"""Pass a conversation to a person, and keep the agent quiet while they have it."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels.lead_mail import lead_mail_settings
from app.config import Settings
from app.connectors.gmail import GmailClient
from app.db.models import Conversation, CustomerConnection, Notification, User, utcnow
from app.db.repositories import add_message
from app.notifications.service import notify

logger = logging.getLogger(__name__)

HANDOFF_REPLY = "I've passed this to our team. Someone will reply here shortly."
NOTIFY_REPLY = "Thanks, a representative will contact you soon."
SUPPORT_ROLE = "support"
MANAGER_ROLE = "manager"
STAFF_ROLES = {SUPPORT_ROLE, MANAGER_ROLE, "admin"}

LEAD_TEMPLATE = "widget_handoff"
STAFF_EMAIL_TEMPLATES = {"escalation", "handoff_message", "escalation_unclaimed", "escalation_managers", LEAD_TEMPLATE, "lead_captured", "usage_notice"}

UNCLAIMED_SUPPORT_AFTER = timedelta(minutes=15)
UNCLAIMED_MANAGER_AFTER = timedelta(minutes=30)
UNCLAIMED_GIVE_UP_AFTER = timedelta(hours=24)

def message_asks_for_a_person(text: str) -> bool:
    folded = text.casefold()
    if "נציג" in folded:
        return True
    scrubbed = re.sub(r"(?<!\w)human\s+resources(?!\w)", " ", folded)
    for phrase in ("human", "representative", "talk to someone"):
        if re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", scrubbed):
            return True
    return False


def contact_line(contact: dict | None, who: str = "Visitor") -> str:
    """The visitor's details as one line, for notifications."""
    parts = [(label, str((contact or {}).get(key) or "").strip()) for label, key in ((who, "name"), ("Contact", "contact"))]
    return " · ".join(f"{label}: {value}" for label, value in parts if value)


_CHAT_APPS = {"telegram": "Telegram", "whatsapp": "WhatsApp", "messenger": "Messenger", "instagram": "Instagram", "sms": "SMS", "line": "LINE"}


def visitor_label(conversation: Conversation) -> str:
    name = _CHAT_APPS.get(conversation.channel)
    return f"{name} user" if name else "Visitor"


def delivery_channels(settings: Settings) -> list[str]:
    channels = ["in_app"]
    if lead_mail_settings(settings) is not None:
        channels.append("email")
    return channels


async def users_with_role(session: AsyncSession, customer_id: str, role: str) -> list[User]:
    result = await session.execute(
        select(User).where(User.customer_id == customer_id, User.role == role)
    )
    return list(result.scalars().all())


async def handoff_recipients(
    session: AsyncSession, customer_id: str, first: str = SUPPORT_ROLE, *, warn: bool = True
) -> list[User]:
    """Support staff; a company without any falls back to its managers, then its admins."""
    chain = (SUPPORT_ROLE, MANAGER_ROLE, "admin")
    for role in chain[chain.index(first):]:
        people = [user for user in await users_with_role(session, customer_id, role) if user.active]
        if people:
            return people
    if warn:
        logger.warning("Handoff for company %s has no staff to notify.", customer_id)
    return []


async def staff_member(session: AsyncSession, customer_id: str, user_id: str) -> User | None:
    user = await session.get(User, user_id)
    if user is None or user.customer_id != customer_id or user.role not in STAFF_ROLES:
        return None
    return user


def staff_may_open(conversation: Conversation) -> bool:
    """Support can open a thread the team was given, including after it returns or closes."""
    # A phone call's transcript has no other place to be read.
    return conversation.handled_by != "agent" or conversation.escalated_at is not None or conversation.channel == "voice"


async def record_event(
    session: AsyncSession,
    conversation: Conversation,
    text: str,
    *,
    run_id: str | None = None,
    extra: dict | None = None,
) -> None:
    await add_message(
        session,
        conversation_id=conversation.id,
        run_id=run_id,
        role="user",
        type="event",
        content={"text": text, **(extra or {})},
    )


async def pass_to_team(
    session: AsyncSession,
    conversation: Conversation,
    *,
    reason: str,
    summary: str,
    settings: Settings,
    run_id: str | None = None,
    contact: dict | None = None,
) -> None:
    """Mark the thread for a person, record the event, and notify support."""
    if contact:
        conversation.escalation_contact = {**contact, "follow_up": False, "delivered": True}
    if conversation.handled_by == "human":
        if contact:
            await record_event(session, conversation, contact_line(contact, visitor_label(conversation)), run_id=run_id)
            await session.commit()
            await notify_waiting_staff(session, conversation, contact_line(contact, visitor_label(conversation)), settings)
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
    people = await handoff_recipients(session, conversation.customer_id)
    await notify_people(
        session,
        people,
        "escalation",
        {
            "reason": conversation.escalation_reason or "",
            "summary": conversation.escalation_summary or "",
            "contact": contact_line(conversation.escalation_contact, visitor_label(conversation)),
            "subject": f"{'An' if conversation.channel in ('instagram', 'sms') else 'A'} {visitor_label(conversation)} needs a person" if conversation.channel in _CHAT_APPS else "A customer needs a person",
        },
        settings,
        conversation,
    )
    from app.core.webhooks import emit

    await emit(session, conversation.customer_id, "handoff.requested", {
        "conversation_id": conversation.id,
        "channel": conversation.channel,
        "reason": conversation.escalation_reason or "",
        "link": f"/app/inbox?conversation={conversation.id}",
    })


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
    people = await handoff_recipients(session, conversation.customer_id)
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
    smtp = lead_mail_settings(settings) is not None
    gmail = False
    if people and not smtp:
        gmail = await _gmail_available(session, conversation.customer_id)
        if not gmail:
            logger.warning(
                "Staff email skipped for company %s (%s): SMTP is not configured and no connected "
                "Gmail account can send. In-app notifications are still delivered.",
                conversation.customer_id,
                template,
            )
    for user in people:
        payload = dict(data)
        address = (user.phone or "").strip()
        if "@" not in address:
            address = (user.email or "").strip()
        emailable = (smtp or gmail) and "@" in address
        if emailable:
            payload["email"] = address
        await notify(
            session,
            user.id,
            template,
            payload,
            channels + ["email"] if gmail and emailable else channels,
            customer_id=conversation.customer_id,
            conversation_id=conversation.id,
        )


async def can_email_staff(session: AsyncSession, customer_id: str, settings: Settings) -> bool:
    return lead_mail_settings(settings) is not None or await _gmail_available(session, customer_id)


async def lead_email_failed(session: AsyncSession, row: Notification) -> None:
    """Every attempt failed. The request stays in the Inbox, marked as not delivered."""
    conversation = await session.get(Conversation, row.conversation_id) if row.conversation_id else None
    if conversation is None:
        return
    conversation.escalation_contact = {**(conversation.escalation_contact or {}), "delivered": False}
    await record_event(session, conversation, f"The handoff email could not be sent: {row.error}")


async def _gmail_available(session: AsyncSession, customer_id: str) -> bool:
    from app.tools.email_tools import gmail_can_send

    connection = await session.get(CustomerConnection, (customer_id, "google"))
    return connection is not None and gmail_can_send(connection.scopes)


async def send_staff_email_by_gmail(settings: Settings, row: Notification) -> bool:
    """Send a queued staff handoff email through Gmail when SMTP is not configured."""
    address = str((row.data or {}).get("email") or "").strip()
    if lead_mail_settings(settings) is not None or row.template not in STAFF_EMAIL_TEMPLATES or not address:
        return False
    subject = str(row.data.get("subject") or "Message")
    await asyncio.to_thread(GmailClient(settings).send, to=address, subject=subject, body=row.body)
    return True


async def remind_unclaimed_handoffs(session: AsyncSession, settings: Settings) -> int:
    """Notify support after 15 minutes, managers after 30. Only the latest due stage, once, within 24 hours."""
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
            "contact": contact_line(conversation.escalation_contact, visitor_label(conversation)),
            "subject": "A customer is still waiting",
        }
        if age > UNCLAIMED_GIVE_UP_AFTER or age < UNCLAIMED_SUPPORT_AFTER:
            continue
        # Earlier stages are never caught up once a later one is due.
        if age >= UNCLAIMED_MANAGER_AFTER:
            role, template = MANAGER_ROLE, "escalation_managers"
        else:
            role, template = SUPPORT_ROLE, "escalation_unclaimed"
        sent += await _notify_once(session, conversation, role, template, payload, settings)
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
    # No warning here: the worker retries this every minute while nobody can be notified.
    people = await handoff_recipients(session, conversation.customer_id, role, warn=False)
    if not people:
        return 0
    from app.companies import load_company, overlay

    bound = overlay(settings, await load_company(session, settings, conversation.customer_id))
    await notify_people(session, people, template, data, bound, conversation)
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
