"""SMS through a company's Twilio number. The shared visitor rules are in app/channels/chat.py.

Every text goes out through _deliver, and every text but the opt-out confirmations through send_sms.
"""

from __future__ import annotations

import re
from dataclasses import replace

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import chat as shared
from app.channels import twilio
from app.channels.text import send_parts
from app.channels.windowed import TEXT_ONLY
from app.config import Settings
from app.db.models import Conversation, SmsChat, SmsOptOut, TwilioConnection
from app.queue.jobs import SMS_UPDATE
from app.security.crypto import decrypt_text

MESSAGE_LIMIT = 1000
GUIDE = (
    "You are replying by SMS text message. Keep the reply short (aim under 300 characters), "
    "with no markdown, and no links unless they are needed."
)
STOP_WORDS = {"stop", "unsubscribe", "הסר"}
START_WORDS = {"start"}
OPTED_OUT = "This number opted out of SMS. Nothing can be sent to it until it sends START."
NOT_CONNECTED = "This company has no Twilio connection."
STOPPED_EN = "You are unsubscribed and will not get more messages. Reply START to subscribe again."
STOPPED_HE = "הוסרת מרשימת התפוצה ולא יישלחו אליך הודעות נוספות. לחידוש יש לשלוח START."
STARTED = "You are subscribed again. How can we help?"


def plain_text(text: str) -> str:
    """The reply without markdown, which a phone would show as stray symbols."""
    text = re.sub(r"```[^\n]*\n?", "", text or "")
    text = re.sub(r"`([^`\n]+)`", r"\1", text)
    text = re.sub(r"!?\[([^\]\n]*)\]\(([^)\s]+)\)", lambda m: m[2] if m[1] in ("", m[2]) else f"{m[1]} ({m[2]})", text)
    text = re.sub(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+", "", text)
    text = re.sub(r"(?m)^[ \t]{0,3}>[ \t]?", "", text)
    text = re.sub(r"(?m)^([ \t]*)[*+][ \t]+", r"\1- ", text)
    text = re.sub(r"\*\*(.+?)\*\*|~~(.+?)~~", lambda m: m[1] or m[2], text)
    text = re.sub(r"(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])", r"\1", text)
    text = re.sub(r"(?<![\w/])(__|_)(?!\s)([^_\n]+?)(?<!\s)\1(?![\w/])", r"\2", text)
    return text.strip()


async def connection_for(session: AsyncSession, company_id: str) -> TwilioConnection | None:
    return await session.scalar(select(TwilioConnection).where(TwilioConnection.company_id == company_id))


async def opted_out(session: AsyncSession, company_id: str, phone: str) -> bool:
    found = await session.scalar(select(SmsOptOut.id).where(SmsOptOut.company_id == company_id, SmsOptOut.phone == phone))
    return found is not None


async def _deliver(settings: Settings, connection: TwilioConnection, to: str, text: str) -> list[str]:
    """Send the text, split when long. Returns Twilio's message ids."""
    token = decrypt_text(settings, connection.token_enc)
    sent: list[str] = []

    async def one(part: str) -> None:
        body = await twilio.call(
            connection.account_sid, token, "POST", "Messages.json",
            {"From": connection.phone_number, "To": to, "Body": part},
        )
        sent.append(str(body.get("sid") or ""))

    await send_parts(text, one, twilio.TwilioError, limit=MESSAGE_LIMIT)
    return sent


async def send_sms(session: AsyncSession, settings: Settings, company_id: str, to: str, text: str) -> list[str]:
    connection = await connection_for(session, company_id)
    if connection is None:
        raise RuntimeError(NOT_CONNECTED)
    if await opted_out(session, company_id, to):
        raise RuntimeError(OPTED_OUT)
    return await _deliver(settings, connection, to, plain_text(text))


async def send_to_customer(session: AsyncSession, settings: Settings, conversation: Conversation, text: str) -> None:
    await send_sms(session, settings, conversation.customer_id, conversation.channel_address or "", text)


async def send_reply(session: AsyncSession, settings: Settings, payload: dict) -> None:
    """A queued staff reply."""
    conversation = await session.get(Conversation, payload.get("conversation_id"))
    if conversation is None:
        raise RuntimeError("Conversation not found.")
    await send_to_customer(session, settings, conversation, str(payload.get("text") or ""))


def keyword(text: str) -> str:
    """"stop" or "start" when the whole message is that word, else ""."""
    word = (text or "").strip().strip(".!\"' ").casefold()
    return "stop" if word in STOP_WORDS else "start" if word in START_WORDS else ""


async def queue_message(session: AsyncSession, connection: TwilioConnection, message_sid: str, sender: str, text: str) -> None:
    await shared.queue_inbound(session, SMS_UPDATE, "sms", connection, message_sid, sender, {"text": text})


async def answer_message(session: AsyncSession, payload: dict, *, settings: Settings, registry, gemini, agents: dict) -> None:
    connection = await session.get(TwilioConnection, payload.get("bot_id"))
    if connection is None:
        return
    company_id = connection.company_id
    sender = str(payload["chat_id"])
    text = str(payload["text"])
    out = await opted_out(session, company_id, sender)
    asked = keyword(text)
    if asked == "stop":
        if out:
            return
        session.add(SmsOptOut(company_id=company_id, phone=sender))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return
        await _deliver(settings, connection, sender, STOPPED_HE if "הסר" in text else STOPPED_EN)
        return
    if out:
        if asked != "start":
            return
        await session.execute(delete(SmsOptOut).where(SmsOptOut.company_id == company_id, SmsOptOut.phone == sender))
        await session.commit()
        await _deliver(settings, connection, sender, STARTED)
        return
    found = await shared.widget_agent(session, connection, agents)
    if found is None:
        return
    widget, agent = found
    if not text:
        await send_sms(session, settings, company_id, sender, TEXT_ONLY)
        return
    chat = await shared.stored_chat(session, SmsChat, connection, widget, sender, sender)
    conversation = await shared.open_conversation(session, "sms", widget, chat)
    agent = replace(agent, instructions=f"{agent.instructions}\n{GUIDE}")
    reply = await shared.visitor_reply(
        session, "sms", chat, conversation, agent, text, settings=settings, registry=registry, gemini=gemini, agents=agents
    )
    if reply and not await opted_out(session, company_id, sender):
        await send_sms(session, settings, company_id, sender, reply)
