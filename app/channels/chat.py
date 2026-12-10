"""What the chat apps share: a company's bot or number works like a second widget, with the same agent, visitor
rules and handoff. Each channel has its own chat table with the same columns."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies.keys import hash_key
from app.config import Settings
from app.core.runner import run_agent
from app.db.models import Contact, ContactSession, Conversation, Job, Widget, utcnow
from app.db.repositories import create_conversation, customer_agent_names
from app.queue.jobs import SEND_KINDS, enqueue
from app.widgets import guest_contact, open_session


def chat_key(channel: str, company_id: str, chat_id: str) -> str:
    """Jobs with the same key run one at a time, oldest first."""
    return f"{company_id}:{chat_id}" if channel == "telegram" else f"{channel}:{company_id}:{chat_id}"


async def queue_inbound(
    session: AsyncSession, kind: str, channel: str, bot, event_id, chat_id: str, payload: dict, run_after: datetime | None = None
) -> None:
    """Queue one message. The job id comes from the channel's message id, so a repeated delivery adds nothing."""
    job_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{channel}:{bot.id}:{event_id}"))
    if await session.get(Job, job_id) is not None:
        return
    session.add(
        Job(
            id=job_id,
            kind=kind,
            customer_id=bot.company_id,
            payload={**payload, "bot_id": bot.id, "chat_id": chat_id, "chat": chat_key(channel, bot.company_id, chat_id)},
            max_attempts=1,  # a second run could repeat the agent's actions; sending retries on its own
            run_after=run_after or utcnow(),
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()


async def queue_reply(session: AsyncSession, conversation: Conversation, text: str) -> None:
    """A staff reply for a chat-app conversation. The thread already holds the message, so this only sends."""
    await enqueue(
        session,
        SEND_KINDS[conversation.channel],
        {
            "conversation_id": conversation.id,
            "text": text,
            "chat": chat_key(conversation.channel, conversation.customer_id, conversation.channel_address or ""),
        },
        customer_id=conversation.customer_id,
    )


async def widget_agent(session: AsyncSession, bot, agents: dict):
    """The widget behind this bot and its agent, or None while either is switched off."""
    widget = await session.get(Widget, bot.widget_id) if bot is not None else None
    if widget is None or not widget.active:
        return None
    enabled = await customer_agent_names(session, bot.company_id)
    agent = agents.get(widget.agent_name)
    if agent is None or widget.agent_name not in (enabled or []):
        return None
    return widget, agent


async def stored_chat(session: AsyncSession, model, bot, widget: Widget, chat_id: str, name: str, **keys):
    """The stored chat, with a guest contact and a contact session on the bot's current widget."""
    same = [getattr(model, key) == value for key, value in keys.items()]
    chat = await session.scalar(select(model).where(model.bot_id == bot.id, model.chat_id == chat_id, *same))
    if chat is not None:
        current = await session.get(ContactSession, chat.contact_session_id)
        if current is not None and current.widget_id == widget.id:
            return chat
        contact = await session.get(Contact, chat.contact_id)
    else:
        contact = await guest_contact(session, widget)
        contact.name = name[:200] or contact.name
    raw = await open_session(session, contact, widget)
    opened = await session.scalar(select(ContactSession).where(ContactSession.token_hash == hash_key(raw)))
    if chat is None:
        chat = model(company_id=bot.company_id, bot_id=bot.id, chat_id=chat_id, contact_id=contact.id, **keys)
        session.add(chat)
    chat.contact_session_id = opened.id
    chat.conversation_id = None
    await session.commit()
    return chat


async def open_conversation(session: AsyncSession, channel: str, widget: Widget, chat, *, restart: bool = False) -> Conversation:
    """The chat's conversation, or a new one when there is none that can continue."""
    conversation = await session.get(Conversation, chat.conversation_id) if chat.conversation_id else None
    if (
        restart
        or conversation is None
        or "closed" in (conversation.handled_by, conversation.status)
        or conversation.agent_name != widget.agent_name
    ):
        conversation = await create_conversation(
            session, customer_id=chat.company_id, agent_name=widget.agent_name, user_id=None, trigger="chat"
        )
        _attach(conversation, channel, chat)
        chat.conversation_id = conversation.id
        await session.commit()
    return conversation


async def visitor_reply(
    session: AsyncSession, channel: str, chat, conversation: Conversation, agent, text: str,
    *, settings: Settings, registry, gemini, agents: dict,
) -> str:
    """Run the agent on one message and return what to send back, which may be nothing."""
    # user_id=None with trigger="chat" is a website visitor: no staff tools, and writes wait for approval.
    result = await run_agent(
        session=session,
        agent=agent,
        settings=settings,
        registry=registry,
        gemini=gemini,
        agents=agents,
        customer_id=chat.company_id,
        conversation_id=conversation.id,
        user_id=None,
        message=text,
        task=None,
        context={},
        trigger="chat",
    )
    if result.conversation_id != chat.conversation_id:  # closed while the message waited
        opened = await session.get(Conversation, result.conversation_id)
        _attach(opened, channel, chat)
        chat.conversation_id = opened.id
        await session.commit()
    return result.reply.strip()


def _attach(conversation: Conversation, channel: str, chat) -> None:
    conversation.contact_id = chat.contact_id
    conversation.contact_session_id = chat.contact_session_id
    conversation.channel = channel
    conversation.channel_address = chat.chat_id
