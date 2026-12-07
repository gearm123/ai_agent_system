"""A company's Telegram bot. The shared visitor rules are in app/channels/chat.py."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import chat as shared
from app.channels import telegram
from app.companies import load_company
from app.config import Settings
from app.db.models import Conversation, TelegramBot, TelegramChat
from app.queue.jobs import TELEGRAM_UPDATE

DEFAULT_GREETING = "Hello. How can we help?"


async def queue_update(session: AsyncSession, bot: TelegramBot, update_id: int, chat_id: str, text: str, name: str) -> None:
    await shared.queue_inbound(session, TELEGRAM_UPDATE, "telegram", bot, update_id, chat_id, {"text": text, "name": name})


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
    found = await shared.widget_agent(session, bot, agents)
    if found is None:
        return
    widget, agent = found
    company = await load_company(session, settings, bot.company_id)
    token = company.telegram_bot_token
    chat_id = str(payload["chat_id"])
    text = str(payload["text"])
    chat = await shared.stored_chat(session, TelegramChat, bot, widget, chat_id, str(payload.get("name") or ""))
    start = text.split()[0].split("@")[0] == "/start"
    conversation = await shared.open_conversation(session, "telegram", widget, chat, restart=start)
    if start:
        await telegram.send_text(token, chat_id, widget.greeting.strip() or DEFAULT_GREETING)
        return
    reply = await shared.visitor_reply(
        session, "telegram", chat, conversation, agent, text, settings=settings, registry=registry, gemini=gemini, agents=agents
    )
    if reply:
        await telegram.send_text(token, chat_id, reply)
