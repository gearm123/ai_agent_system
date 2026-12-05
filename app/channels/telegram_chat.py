"""A company's Telegram bot works like a second widget: the same agent, visitor rules and handoff."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import telegram
from app.companies import load_company
from app.companies.keys import hash_key
from app.config import Settings
from app.core.runner import run_agent
from app.db.models import Contact, ContactSession, Conversation, Job, TelegramBot, TelegramChat, Widget
from app.db.repositories import create_conversation, customer_agent_names
from app.queue.jobs import TELEGRAM_SEND, TELEGRAM_UPDATE, enqueue
from app.widgets import guest_contact, open_session

DEFAULT_GREETING = "Hello. How can we help?"


def _chat_key(company_id: str, chat_id: str) -> str:
    return f"{company_id}:{chat_id}"


async def queue_update(session: AsyncSession, bot: TelegramBot, update_id: int, chat_id: str, text: str, name: str) -> None:
    """Queue one message. The job id comes from update_id, so a repeated delivery adds nothing."""
    job_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"telegram:{bot.id}:{update_id}"))
    if await session.get(Job, job_id) is not None:
        return
    session.add(
        Job(
            id=job_id,
            kind=TELEGRAM_UPDATE,
            customer_id=bot.company_id,
            payload={"bot_id": bot.id, "chat_id": chat_id, "text": text, "name": name, "chat": _chat_key(bot.company_id, chat_id)},
            max_attempts=1,  # a second run could repeat the agent's actions; sending retries on its own
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()


async def queue_reply(session: AsyncSession, conversation: Conversation, text: str) -> None:
    """A staff reply for a Telegram chat. The thread already holds the message, so this only sends."""
    await enqueue(
        session,
        TELEGRAM_SEND,
        {
            "conversation_id": conversation.id,
            "text": text,
            "chat": _chat_key(conversation.customer_id, conversation.channel_address or ""),
        },
        customer_id=conversation.customer_id,
    )


async def send_reply(session: AsyncSession, settings: Settings, payload: dict) -> None:
    conversation = await session.get(Conversation, payload.get("conversation_id"))
    if conversation is None:
        raise RuntimeError("Conversation not found.")
    company = await load_company(session, settings, conversation.customer_id)
    if not company.telegram_bot_token:
        raise RuntimeError("This company has no Telegram bot.")
    await telegram.send_text(company.telegram_bot_token, conversation.channel_address or "", str(payload.get("text") or ""))


async def answer_update(session: AsyncSession, payload: dict, *, settings: Settings, registry, gemini, agents: dict) -> None:
    bot = await session.get(TelegramBot, payload.get("bot_id"))
    widget = await session.get(Widget, bot.widget_id) if bot is not None else None
    if widget is None or not widget.active:
        return
    enabled = await customer_agent_names(session, bot.company_id)
    agent = agents.get(widget.agent_name)
    if agent is None or widget.agent_name not in (enabled or []):
        return
    company = await load_company(session, settings, bot.company_id)
    token = company.telegram_bot_token
    chat_id = str(payload["chat_id"])
    text = str(payload["text"])
    chat = await _chat(session, bot, widget, chat_id, str(payload.get("name") or ""))
    start = text.split()[0].split("@")[0] == "/start"
    conversation = await session.get(Conversation, chat.conversation_id) if chat.conversation_id else None
    if (
        start
        or conversation is None
        or "closed" in (conversation.handled_by, conversation.status)
        or conversation.agent_name != widget.agent_name
    ):
        conversation = await create_conversation(
            session, customer_id=bot.company_id, agent_name=widget.agent_name, user_id=None, trigger="chat"
        )
        _attach(conversation, chat)
        chat.conversation_id = conversation.id
        await session.commit()
    if start:
        await telegram.send_text(token, chat_id, widget.greeting.strip() or DEFAULT_GREETING)
        return
    # user_id=None with trigger="chat" is a website visitor: no staff tools, and writes wait for approval.
    result = await run_agent(
        session=session,
        agent=agent,
        settings=settings,
        registry=registry,
        gemini=gemini,
        agents=agents,
        customer_id=bot.company_id,
        conversation_id=conversation.id,
        user_id=None,
        message=text,
        task=None,
        context={},
        trigger="chat",
    )
    if result.conversation_id != chat.conversation_id:  # closed while the message waited
        opened = await session.get(Conversation, result.conversation_id)
        _attach(opened, chat)
        chat.conversation_id = opened.id
        await session.commit()
    if result.reply.strip():
        await telegram.send_text(token, chat_id, result.reply)


def _attach(conversation: Conversation, chat: TelegramChat) -> None:
    conversation.contact_id = chat.contact_id
    conversation.contact_session_id = chat.contact_session_id
    conversation.channel = "telegram"
    conversation.channel_address = chat.chat_id


async def _chat(session: AsyncSession, bot: TelegramBot, widget: Widget, chat_id: str, name: str) -> TelegramChat:
    """The stored chat, with a guest contact and a contact session on the bot's current widget."""
    chat = await session.scalar(select(TelegramChat).where(TelegramChat.bot_id == bot.id, TelegramChat.chat_id == chat_id))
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
        chat = TelegramChat(company_id=bot.company_id, bot_id=bot.id, chat_id=chat_id, contact_id=contact.id)
        session.add(chat)
    chat.contact_session_id = opened.id
    chat.conversation_id = None
    await session.commit()
    return chat
