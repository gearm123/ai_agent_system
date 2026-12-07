"""A company's WhatsApp number. The shared visitor rules are in app/channels/chat.py.

WhatsApp allows free-form messages only within 24 hours of the customer's last message.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import chat as shared
from app.channels import whatsapp
from app.companies import load_company
from app.config import Settings
from app.db.models import Conversation, WhatsAppChat, WhatsAppNumber, utcnow
from app.queue.jobs import WHATSAPP_UPDATE

logger = logging.getLogger(__name__)

WINDOW = timedelta(hours=24)
WINDOW_CLOSED = "WhatsApp only allows template messages after 24 hours"
TEXT_ONLY = "I can only read text messages for now"
NOT_CONNECTED = "This company has no WhatsApp number."


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _sent_at(seconds: float) -> datetime:
    return min(datetime.fromtimestamp(seconds, timezone.utc), utcnow())


async def window_open(session: AsyncSession, conversation: Conversation) -> bool:
    last = await session.scalar(
        select(func.max(WhatsAppChat.last_inbound_at)).where(
            WhatsAppChat.company_id == conversation.customer_id,
            WhatsAppChat.chat_id == (conversation.channel_address or ""),
        )
    )
    return last is not None and utcnow() - _utc(last) < WINDOW


async def queue_message(
    session: AsyncSession, number: WhatsAppNumber, message_id: str, chat_id: str, text: str, name: str, at: int
) -> None:
    """Note when the customer wrote, then queue. An empty text is a message that is not text."""
    await session.execute(
        update(WhatsAppChat)
        .where(WhatsAppChat.bot_id == number.id, WhatsAppChat.chat_id == chat_id)
        .values(last_inbound_at=_sent_at(at))
    )
    await session.commit()
    await shared.queue_inbound(
        session, WHATSAPP_UPDATE, "whatsapp", number, message_id, chat_id,
        {"text": text, "name": name, "message_id": message_id, "at": at},
    )


async def send_to_customer(session: AsyncSession, settings: Settings, conversation: Conversation, text: str) -> None:
    """A message the customer did not just ask for: staff, reminders, finished approvals. Refused outside the window."""
    company = await load_company(session, settings, conversation.customer_id)
    if not company.whatsapp_token:
        raise RuntimeError(NOT_CONNECTED)
    if not await window_open(session, conversation):
        raise RuntimeError(WINDOW_CLOSED)
    await whatsapp.send_text(company.whatsapp_token, company.whatsapp_phone_id, conversation.channel_address or "", text)


async def send_reply(session: AsyncSession, settings: Settings, payload: dict) -> None:
    conversation = await session.get(Conversation, payload.get("conversation_id"))
    if conversation is None:
        raise RuntimeError("Conversation not found.")
    await send_to_customer(session, settings, conversation, str(payload.get("text") or ""))


async def answer_message(session: AsyncSession, payload: dict, *, settings: Settings, registry, gemini, agents: dict) -> None:
    number = await session.get(WhatsAppNumber, payload.get("bot_id"))
    found = await shared.widget_agent(session, number, agents)
    if found is None:
        return
    widget, agent = found
    company = await load_company(session, settings, number.company_id)
    token, phone_id = company.whatsapp_token, company.whatsapp_phone_id
    chat_id = str(payload["chat_id"])
    text = str(payload["text"])
    chat = await shared.stored_chat(session, WhatsAppChat, number, widget, chat_id, str(payload.get("name") or ""))
    at = _sent_at(payload["at"])
    chat.last_inbound_at = max(_utc(chat.last_inbound_at), at) if chat.last_inbound_at else at
    await session.commit()
    try:
        await whatsapp.mark_read(token, phone_id, str(payload["message_id"]))
    except whatsapp.WhatsAppError as exc:  # the answer matters more than the read tick
        logger.warning("Could not mark a WhatsApp message read for company %s: %s", number.company_id, exc)
    if not text:
        await whatsapp.send_text(token, phone_id, chat_id, TEXT_ONLY)
        return
    conversation = await shared.open_conversation(session, "whatsapp", widget, chat)
    reply = await shared.visitor_reply(
        session, "whatsapp", chat, conversation, agent, text, settings=settings, registry=registry, gemini=gemini, agents=agents
    )
    if reply:
        await whatsapp.send_text(token, phone_id, chat_id, reply)
