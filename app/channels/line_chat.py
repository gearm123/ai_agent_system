"""LINE through a company's Messaging API channel. The shared visitor rules are in app/channels/chat.py.

A reply to an event uses its free reply token. Everything else, and a reply whose token no longer works, is pushed.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import chat as shared
from app.channels import line
from app.channels.sms_chat import plain_text
from app.channels.text import SEND_ATTEMPTS, split_message
from app.config import Settings
from app.db.models import Conversation, LineChat, LineConnection, utcnow
from app.queue.jobs import LINE_UPDATE
from app.security.crypto import decrypt_text

logger = logging.getLogger(__name__)

MESSAGE_LIMIT = 5000  # LINE counts UTF-16 code units
MAX_MESSAGES = 5  # in one reply or push
GUIDE = "You are replying in a LINE chat. Keep the reply short, in plain text with no markdown."
NOT_CONNECTED = "This company has no LINE connection."
UNFOLLOWED = "This person blocked or unfollowed the LINE account. Nothing can be sent to them."
TEXT_ONLY = {
    "en": "Thanks! Text messages work best here, so please type your question.",
    "he": "תודה! כאן הכי טוב לכתוב הודעת טקסט, אז אפשר להקליד את השאלה.",
    "th": "ขอบคุณค่ะ ที่นี่ข้อความตัวอักษรใช้ได้ดีที่สุด กรุณาพิมพ์คำถามของคุณ",
}


def _units(text: str) -> int:
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def message_parts(text: str) -> list[str]:
    """The reply without markdown, as at most five LINE messages. Anything past the fifth is dropped."""
    parts = []
    for part in split_message(plain_text(text), MESSAGE_LIMIT):
        # A part full of emoji is longer in LINE's count than in characters.
        parts += [part] if _units(part) <= MESSAGE_LIMIT else split_message(part, MESSAGE_LIMIT // 2)
    return parts[:MAX_MESSAGES]


def script_language(text: str) -> str:
    """"he", "th" or "en" by the letters written, "" when there are none to tell by."""
    if any("֐" <= char <= "׿" for char in text):
        return "he"
    if any("฀" <= char <= "๿" for char in text):
        return "th"
    return "en" if any(char.isascii() and char.isalpha() for char in text) else ""


async def connection_for(session: AsyncSession, company_id: str) -> LineConnection | None:
    return await session.scalar(select(LineConnection).where(LineConnection.company_id == company_id))


async def _chat(session: AsyncSession, connection: LineConnection, user_id: str) -> LineChat | None:
    return await session.scalar(select(LineChat).where(LineChat.bot_id == connection.id, LineChat.chat_id == user_id))


async def unfollowed(session: AsyncSession, company_id: str, user_id: str) -> bool:
    found = await session.scalar(
        select(LineChat.id).where(
            LineChat.company_id == company_id, LineChat.chat_id == user_id, LineChat.unfollowed_at.is_not(None)
        )
    )
    return found is not None


async def _push(token: str, to: str, messages: list[dict]) -> None:
    """The same retry key on every attempt, so LINE delivers the messages once."""
    key = str(uuid.uuid4())
    for attempt in range(1, SEND_ATTEMPTS + 1):
        try:
            await line.call(token, "POST", "message/push", {"to": to, "messages": messages}, retry_key=key)
            return
        except line.LineError as exc:
            if exc.status == 409:  # an earlier attempt was accepted
                return
            if attempt == SEND_ATTEMPTS or (exc.status is not None and exc.status < 500):
                raise
            await asyncio.sleep(attempt)


async def _deliver(settings: Settings, connection: LineConnection, to: str, text: str, reply_token: str = "") -> None:
    messages = [{"type": "text", "text": part} for part in message_parts(text)]
    if not messages:
        return
    token = decrypt_text(settings, connection.token_enc)
    if reply_token:
        try:
            await line.call(token, "POST", "message/reply", {"replyToken": reply_token, "messages": messages})
            return
        except line.LineError as exc:
            if exc.status != 400:  # 400 is an expired or used token; anything else may have been delivered
                raise
    await _push(token, to, messages)


async def send_to_customer(session: AsyncSession, settings: Settings, conversation: Conversation, text: str) -> None:
    """A message the person did not just ask for: staff, reminders, finished approvals."""
    connection = await connection_for(session, conversation.customer_id)
    if connection is None:
        raise RuntimeError(NOT_CONNECTED)
    to = conversation.channel_address or ""
    if await unfollowed(session, conversation.customer_id, to):
        raise RuntimeError(UNFOLLOWED)
    await _deliver(settings, connection, to, text)


async def send_reply(session: AsyncSession, settings: Settings, payload: dict) -> None:
    """A queued staff reply."""
    conversation = await session.get(Conversation, payload.get("conversation_id"))
    if conversation is None:
        raise RuntimeError("Conversation not found.")
    await send_to_customer(session, settings, conversation, str(payload.get("text") or ""))


async def queue_event(session: AsyncSession, connection: LineConnection, event_id: str, user_id: str, event: dict) -> None:
    await shared.queue_inbound(session, LINE_UPDATE, "line", connection, event_id, user_id, event)


async def _profile(settings: Settings, connection: LineConnection, user_id: str) -> tuple[str, str]:
    """The person's display name and language, as far as LINE tells."""
    try:
        found = await line.call(decrypt_text(settings, connection.token_enc), "GET", f"profile/{user_id}")
    except line.LineError as exc:
        logger.warning("Could not read a LINE profile for company %s: %s", connection.company_id, exc)
        return "", ""
    code = str(found.get("language") or "").lower()
    language = "he" if code.startswith(("he", "iw")) else "th" if code.startswith("th") else "en" if code else ""
    return str(found.get("displayName") or ""), language


async def answer_event(session: AsyncSession, payload: dict, *, settings: Settings, registry, gemini, agents: dict) -> None:
    connection = await session.get(LineConnection, payload.get("bot_id"))
    if connection is None:
        return
    user_id = str(payload["chat_id"])
    kind = payload.get("type")
    chat = await _chat(session, connection, user_id)
    if kind == "unfollow":
        if chat is not None:
            chat.unfollowed_at = utcnow()
            await session.commit()
        return
    if chat is not None and chat.unfollowed_at is not None:
        chat.unfollowed_at = None
        await session.commit()
    found = await shared.widget_agent(session, connection, agents)
    if found is None:
        return
    widget, agent = found
    token = str(payload.get("reply_token") or "")
    if kind == "follow":
        await _deliver(settings, connection, user_id, widget.greeting or "", token)
        return
    text = str(payload.get("text") or "")
    if not text:
        conversation = await session.get(Conversation, chat.conversation_id) if chat and chat.conversation_id else None
        if conversation is not None and conversation.handled_by == "human":
            return  # a person has the thread, so nothing automatic goes out
        language = chat.language if chat else (await _profile(settings, connection, user_id))[1]
        language = language or script_language(widget.greeting or "") or "en"
        await _deliver(settings, connection, user_id, TEXT_ONLY[language], token)
        return
    name, language = ("", "") if chat else await _profile(settings, connection, user_id)
    chat = await shared.stored_chat(session, LineChat, connection, widget, user_id, name or "LINE user")
    chat.language = script_language(text) or chat.language or language
    await session.commit()
    conversation = await shared.open_conversation(session, "line", widget, chat)
    agent = replace(agent, instructions=f"{agent.instructions}\n{GUIDE}")
    reply = await shared.visitor_reply(
        session, "line", chat, conversation, agent, text, settings=settings, registry=registry, gemini=gemini, agents=agents
    )
    if reply:
        await _deliver(settings, connection, user_id, reply, token)
