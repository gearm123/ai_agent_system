"""A staff member talks to the company's assistant in Teams. Each chat or reply chain is one staff conversation."""

from __future__ import annotations

import logging
import re

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import teams
from app.channels.slack_chat import CANT_DECIDE, DECIDED, NO_AGENT, _agent_names, _say
from app.channels.teams_cards import card_for, place, post_cards, refresh_card, tenant_of
from app.config import Settings
from app.core.runner import run_agent
from app.db.models import Conversation, TeamsTenant, User, utcnow
from app.db.repositories import create_conversation
from app.deps import Actor
from app.staff.access import PLATFORM_ROLE, require_section, sections_for

logger = logging.getLogger(__name__)

CHANNEL = "teams"
LINK_COMMAND = re.compile(r"^link\s+([0-9a-f]{16})$", re.IGNORECASE)
NOT_LINKED = (
    "This organization isn't linked yet. A company admin gets a code in the setup page, under Microsoft Teams, and sends me here, in a private chat: link <code>",
    "הארגון הזה עדיין לא מקושר. מנהל החברה מקבל קוד בדף ההגדרות, תחת Microsoft Teams, ושולח לי בצ'אט פרטי: link <code>",
)
LINKED = "Linked. Staff can now talk to the assistant here.\nהקישור בוצע. אפשר לדבר עם העוזר כאן."
BAD_CODE = "That code is wrong or expired. Make a new one in the setup page.\nהקוד שגוי או שפג תוקפו. צרו קוד חדש בדף ההגדרות."
TAKEN = "This organization is already linked to another company.\nהארגון הזה כבר מקושר לחברה אחרת."
UNLINKED = (
    "I can't match you to a staff account. Your Microsoft sign-in email must be the same as your staff account's email.",
    "לא מצאתי עבורכם חשבון צוות. כתובת ההתחברות שלכם ל-Microsoft חייבת להיות זהה לכתובת של חשבון הצוות.",
)


async def send_to_thread(session: AsyncSession, settings: Settings, conversation: Conversation, text: str) -> None:
    """A later message for a Teams conversation, such as the answer after an approval. Dropped once unlinked."""
    tenant = await tenant_of(session, conversation.customer_id)
    chat_id = place(tenant, conversation)
    if chat_id:
        await teams.say(settings, tenant.service_url, chat_id, text)


async def _link(session: AsyncSession, code: str, tenant_id: str, service_url: str) -> str:
    """Bind the tenant to the company that made the code. Returns the reply."""
    row = await session.scalar(
        select(TeamsTenant).where(TeamsTenant.link_code == code, TeamsTenant.link_expires_at > utcnow())
    )
    if row is None:
        return BAD_CODE
    other = await session.scalar(select(TeamsTenant.id).where(TeamsTenant.tenant_id == tenant_id, TeamsTenant.id != row.id))
    if other:
        return TAKEN
    try:
        taken = await session.execute(
            update(TeamsTenant)
            .where(TeamsTenant.id == row.id, TeamsTenant.link_code == code)
            .values(tenant_id=tenant_id, service_url=service_url, link_code=None, link_expires_at=None, updated_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    except IntegrityError:  # another company took the tenant at the same moment
        await session.rollback()
        return TAKEN
    return LINKED if taken.rowcount == 1 else BAD_CODE


async def _staff_user(
    session: AsyncSession, settings: Settings, company_id: str, service_url: str, chat_id: str, sender: str
) -> User | None:
    found = await teams.member(settings, service_url, chat_id, sender)
    for value in (found.get("email"), found.get("userPrincipalName")):
        email = str(value or "").strip().lower()
        if not email:
            continue
        user = await session.scalar(
            select(User)
            .where(
                User.customer_id == company_id,
                User.active.is_(True),
                User.role != PLATFORM_ROLE,
                func.lower(User.email) == email,
            )
            .order_by(User.id)
            .limit(1)
        )
        if user is not None:
            return user
    return None


def _attach(conversation: Conversation, key: str, chat_id: str) -> None:
    conversation.channel = CHANNEL
    conversation.channel_address = chat_id[:200]  # the whole id is in thread_key
    conversation.thread_key = key


async def answer_event(session: AsyncSession, payload: dict, *, settings: Settings, registry, gemini, agents: dict) -> None:
    tenant_id, chat_id, service_url = str(payload["tenant_id"]), str(payload["conversation"]), str(payload["service_url"])
    text = str(payload["text"])
    tenant = await session.scalar(select(TeamsTenant).where(TeamsTenant.tenant_id == tenant_id))
    command = LINK_COMMAND.match(text) if payload.get("personal") else None
    if command:
        await teams.say(settings, service_url, chat_id, await _link(session, command[1].lower(), tenant_id, service_url))
        return
    if tenant is None:
        await teams.say(settings, service_url, chat_id, _say(NOT_LINKED, text))
        return
    company_id = tenant.company_id
    user = await _staff_user(session, settings, company_id, service_url, chat_id, str(payload["user"]))
    if user is None:
        await teams.say(settings, service_url, chat_id, _say(UNLINKED, text))
        return
    names = await _agent_names(session, user, company_id, agents)
    if not names:
        await teams.say(settings, service_url, chat_id, _say(NO_AGENT, text))
        return
    user_id = user.id
    # A conversation is private to its person, so each person in a shared thread has their own.
    key = f"{CHANNEL}:{tenant_id}:{chat_id}"
    conversation = await session.scalar(
        select(Conversation).where(
            Conversation.customer_id == company_id, Conversation.user_id == user_id, Conversation.thread_key == key
        )
    )
    if conversation is not None and conversation.agent_name not in names:
        conversation.thread_key = None  # this agent was taken away, so the thread starts again
        await session.commit()
        conversation = None
    if conversation is None:
        conversation = await create_conversation(
            session, customer_id=company_id, agent_name=names[0], user_id=user_id, trigger="chat", title=text[:200]
        )
        _attach(conversation, key, chat_id)
        await session.commit()
    conversation_id = conversation.id
    result = await run_agent(
        session=session,
        agent=agents[conversation.agent_name],
        settings=settings,
        registry=registry,
        gemini=gemini,
        agents=agents,
        customer_id=company_id,
        conversation_id=conversation_id,
        user_id=user_id,
        message=text,
        task=None,
        context={},
        trigger="chat",
    )
    if result.conversation_id != conversation_id:  # the old one was closed
        old = await session.get(Conversation, conversation_id)
        old.thread_key = None
        await session.flush()
        _attach(await session.get(Conversation, result.conversation_id), key, chat_id)
        await session.commit()
    if result.reply.strip():
        await teams.say(settings, service_url, chat_id, result.reply.strip())
    await post_cards(session, settings, result.conversation_id, result.run_id)


async def decide(session: AsyncSession, payload: dict, *, settings: Settings) -> None:
    """A pressed button, decided by the same code and checks as in the staff app."""
    from app.api.staff_app import approve_pending, decide_message, pending_approval, reject_pending

    tenant = await session.scalar(select(TeamsTenant).where(TeamsTenant.tenant_id == str(payload["tenant_id"])))
    if tenant is None:
        return
    company_id = tenant.company_id
    action, ref_id = str(payload["action"]), str(payload["ref_id"])
    chat_id, service_url = str(payload["conversation"]), str(payload["service_url"])
    card = await card_for(session, ref_id)
    if card is None or card.company_id != company_id:
        return
    card_id, in_hebrew = card.id, card.hebrew

    async def refuse(pair: tuple[str, str]) -> None:  # Teams has no message only the presser sees
        await teams.say(settings, service_url, chat_id, pair[in_hebrew])

    user = await _staff_user(session, settings, company_id, service_url, chat_id, str(payload["user"]))
    if user is None:
        await refuse(CANT_DECIDE)
        return
    actor = Actor(customer_id=company_id, user_id=user.id, via=CHANNEL)
    try:
        if action in ("approve", "reject"):
            require_section(await sections_for(session, user, company_id), "approvals")
            row = await pending_approval(session, actor, ref_id)
            if action == "approve":
                await approve_pending(session, actor, row)
            else:
                await reject_pending(session, actor, row, None)
        else:
            await decide_message(session, settings, actor, user, ref_id, accept=action == "accept")
    except HTTPException as exc:
        await session.rollback()
        await refuse(DECIDED if exc.status_code == 409 else CANT_DECIDE)
        if exc.status_code == 409:  # in case the card still shows buttons
            await refresh_card(session, settings, card_id)
