"""Meta's chat apps: WhatsApp, Messenger and Instagram. The shared visitor rules are in app/channels/chat.py.

Each allows free-form messages only within 24 hours of the person's last message.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import chat as shared
from app.channels import meta, whatsapp, whatsapp_coexist
from app.companies import CompanyCredentials, load_company
from app.config import Settings
from app.db.models import Conversation, MetaChat, MetaPage, WhatsAppChat, WhatsAppNumber, utcnow
from app.queue.jobs import META_UPDATE, WHATSAPP_UPDATE

logger = logging.getLogger(__name__)

WINDOW = timedelta(hours=24)
TEXT_ONLY = "I can only read text messages for now"


@dataclass(frozen=True)
class Channel:
    name: str  # Conversation.channel
    config: type  # the company's connection
    chats: type
    update_kind: str
    closed: str  # why a message is refused outside the window
    missing: str
    connected: Callable[[CompanyCredentials], str]
    send: Callable[[CompanyCredentials, str, str], Awaitable]
    keys: dict = field(default_factory=dict)  # what tells its chats apart in a shared table
    mark_read: Callable[[CompanyCredentials, str], Awaitable] | None = None


def _meta(name: str, label: str) -> Channel:
    return Channel(
        name=name,
        config=MetaPage,
        chats=MetaChat,
        update_kind=META_UPDATE,
        closed=f"{label} only allows replies within 24 hours of the person's last message",
        missing="This company has no Facebook Page.",
        connected=lambda company: company.meta_page_token,
        send=lambda company, to, text: meta.send_text(company.meta_page_token, company.meta_page_id, name, to, text),
        keys={"channel": name},
    )


CHANNELS = {
    "whatsapp": Channel(
        name="whatsapp",
        config=WhatsAppNumber,
        chats=WhatsAppChat,
        update_kind=WHATSAPP_UPDATE,
        closed="WhatsApp only allows template messages after 24 hours",
        missing="This company has no WhatsApp number.",
        connected=lambda company: company.whatsapp_token,
        send=lambda company, to, text: whatsapp.send_text(company.whatsapp_token, company.whatsapp_phone_id, to, text),
        mark_read=lambda company, message_id: whatsapp.mark_read(company.whatsapp_token, company.whatsapp_phone_id, message_id),
    ),
    "messenger": _meta("messenger", "Messenger"),
    "instagram": _meta("instagram", "Instagram"),
}


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _sent_at(seconds: float) -> datetime:
    return min(datetime.fromtimestamp(seconds, timezone.utc), utcnow())


def _matching(channel: Channel) -> list:
    return [getattr(channel.chats, key) == value for key, value in channel.keys.items()]


async def window_open(session: AsyncSession, conversation: Conversation) -> bool:
    channel = CHANNELS[conversation.channel]
    last = await session.scalar(
        select(func.max(channel.chats.last_inbound_at)).where(
            channel.chats.company_id == conversation.customer_id,
            channel.chats.chat_id == (conversation.channel_address or ""),
            *_matching(channel),
        )
    )
    return last is not None and utcnow() - _utc(last) < WINDOW


async def queue_message(
    session: AsyncSession, name: str, config, message_id: str, chat_id: str, text: str, sender_name: str, at: int,
    delay: timedelta = timedelta(),
) -> None:
    """Note when the person wrote, then queue. An empty text is a message that is not text."""
    channel = CHANNELS[name]
    await session.execute(
        update(channel.chats)
        .where(channel.chats.bot_id == config.id, channel.chats.chat_id == chat_id, *_matching(channel))
        .values(last_inbound_at=_sent_at(at))
    )
    await session.commit()
    await shared.queue_inbound(
        session, channel.update_kind, name, config, message_id, chat_id,
        {"channel": name, "text": text, "name": sender_name, "message_id": message_id, "at": at},
        utcnow() + delay,
    )


async def send_to_customer(session: AsyncSession, settings: Settings, conversation: Conversation, text: str) -> None:
    """A message the person did not just ask for: staff, reminders, finished approvals. Refused outside the window."""
    channel = CHANNELS[conversation.channel]
    company = await load_company(session, settings, conversation.customer_id)
    if not channel.connected(company):
        raise RuntimeError(channel.missing)
    if not await window_open(session, conversation):
        raise RuntimeError(channel.closed)
    await channel.send(company, conversation.channel_address or "", text)


async def send_reply(session: AsyncSession, settings: Settings, payload: dict) -> None:
    conversation = await session.get(Conversation, payload.get("conversation_id"))
    if conversation is None:
        raise RuntimeError("Conversation not found.")
    await send_to_customer(session, settings, conversation, str(payload.get("text") or ""))


async def answer_message(session: AsyncSession, payload: dict, *, settings: Settings, registry, gemini, agents: dict) -> None:
    channel = CHANNELS[payload.get("channel") or "whatsapp"]
    config = await session.get(channel.config, payload.get("bot_id"))
    if payload.get("echo"):  # the owner's own reply: only recorded
        if config is not None:
            await whatsapp_coexist.record_echo(session, config, payload)
        return
    if not getattr(config, "answers", True):  # switched off while the message waited
        return
    found = await shared.widget_agent(session, config, agents)
    if found is None:
        return
    widget, agent = found
    company = await load_company(session, settings, config.company_id)
    if getattr(config, "coexistence", False):
        await whatsapp_coexist.answer(
            session, config, widget, agent, company, payload,
            settings=settings, registry=registry, gemini=gemini, agents=agents,
        )
        return
    chat_id = str(payload["chat_id"])
    text = str(payload["text"])
    chat = await shared.stored_chat(
        session, channel.chats, config, widget, chat_id, str(payload.get("name") or ""), **channel.keys
    )
    at = _sent_at(payload["at"])
    chat.last_inbound_at = max(_utc(chat.last_inbound_at), at) if chat.last_inbound_at else at
    await session.commit()
    if channel.mark_read:
        try:
            await channel.mark_read(company, str(payload["message_id"]))
        except whatsapp.WhatsAppError as exc:  # the answer matters more than the read tick
            logger.warning("Could not mark a message read for company %s: %s", config.company_id, exc)
    if not text:
        await channel.send(company, chat_id, TEXT_ONLY)
        return
    conversation = await shared.open_conversation(session, channel.name, widget, chat)
    reply = await shared.visitor_reply(
        session, channel.name, chat, conversation, agent, text, settings=settings, registry=registry, gemini=gemini, agents=agents
    )
    if reply:
        await channel.send(company, chat_id, reply)
