"""Connect a company's Telegram bot, and receive its messages."""

from __future__ import annotations

import logging
import re
import secrets

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.public_chat import _limiter
from app.api.widgets import _admin
from app.channels import telegram
from app.channels.telegram_chat import queue_update
from app.companies.keys import hash_key
from app.db.models import Customer, TelegramBot, TelegramChat, Widget, new_id, utcnow
from app.deps import get_session, identify
from app.knowledge.sanitize import clean_text
from app.security.crypto import decrypt_text, encrypt_text

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/telegram", dependencies=[Depends(identify)])
webhook_router = APIRouter()

_TOKEN = re.compile(r"\d{3,20}:[A-Za-z0-9_-]{10,100}")


class BotIn(BaseModel):
    token: str = Field(min_length=1, max_length=200)
    widget_id: str = Field(min_length=1)


def _public(bot: TelegramBot | None) -> dict:
    """The token and the webhook secret never leave the server."""
    if bot is None:
        return {"configured": False}
    return {"configured": True, "bot_username": bot.bot_username, "widget_id": bot.widget_id}


async def _bot(session: AsyncSession, company_id: str) -> TelegramBot | None:
    return await session.scalar(select(TelegramBot).where(TelegramBot.company_id == company_id))


async def _drop_webhook(request: Request, bot: TelegramBot) -> bool:
    try:
        await telegram.call(decrypt_text(request.app.state.settings, bot.token_enc), "deleteWebhook")
    except Exception as exc:  # a revoked token must not keep the bot from being removed
        logger.warning("Could not remove the Telegram webhook for company %s: %s", bot.company_id, type(exc).__name__)
        return False
    return True


async def _remove(session: AsyncSession, bot: TelegramBot) -> None:
    await session.execute(delete(TelegramChat).where(TelegramChat.bot_id == bot.id))
    await session.delete(bot)
    await session.flush()


@router.get("/{company_id}")
async def get_bot(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    return _public(await _bot(session, company_id))


@router.put("/{company_id}")
async def save_bot(company_id: str, body: BotIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    if await session.get(Customer, company_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    widget = await session.get(Widget, body.widget_id)
    if widget is None or widget.company_id != company_id:
        raise HTTPException(status_code=404, detail="Widget not found.")
    token = body.token.strip()
    if not _TOKEN.fullmatch(token):
        raise HTTPException(status_code=400, detail="This is not a Telegram bot token.")
    try:
        me = await telegram.call(token, "getMe")
    except telegram.TelegramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    username = str((me or {}).get("username") or "")[:64]
    taken = await session.scalar(
        select(TelegramBot.id).where(TelegramBot.bot_username == username, TelegramBot.company_id != company_id)
    )
    if taken:
        raise HTTPException(status_code=409, detail="This bot is already connected to another company.")
    current = await _bot(session, company_id)
    replaced = current if current is not None and current.bot_username != username else None
    bot_id = current.id if current is not None and replaced is None else new_id()
    secret = secrets.token_urlsafe(32)
    base = request.app.state.settings.public_base_url.rstrip("/")
    try:
        await telegram.call(
            token,
            "setWebhook",
            {"url": f"{base}/public/telegram/{bot_id}", "secret_token": secret, "allowed_updates": ["message"]},
        )
    except telegram.TelegramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if replaced is not None:
        await _drop_webhook(request, replaced)
        await _remove(session, replaced)
        current = None
    if current is None:
        current = TelegramBot(id=bot_id, company_id=company_id)
        session.add(current)
    current.widget_id = widget.id
    current.token_enc = encrypt_text(request.app.state.settings, token)
    current.webhook_secret_hash = hash_key(secret)
    current.bot_username = username
    current.updated_at = utcnow()
    await session.commit()
    return _public(current)


@router.delete("/{company_id}")
async def delete_bot(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    bot = await _bot(session, company_id)
    if bot is None:
        raise HTTPException(status_code=404, detail="This company has no Telegram bot.")
    removed = await _drop_webhook(request, bot)
    await _remove(session, bot)
    await session.commit()
    return {"deleted": True, "webhook_removed": removed}


@webhook_router.post("/public/telegram/{bot_id}")
async def webhook(
    bot_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict:
    """Check the secret and queue. The worker answers, so Telegram is not kept waiting."""
    bot = await session.get(TelegramBot, bot_id)
    given = hash_key(x_telegram_bot_api_secret_token or "")
    if bot is None or not secrets.compare_digest(given, bot.webhook_secret_hash):
        raise HTTPException(status_code=401, detail="Unknown webhook.")
    try:
        update = await request.json()
        update_id = int(update["update_id"])
        message = update["message"]
        private = message["chat"]["type"] == "private"
        chat_id = str(int(message["chat"]["id"]))
        text = clean_text(str(message.get("text") or "")).strip()
        sender = message.get("from") or {}
        name = " ".join(clean_text(str(sender.get(key) or "")) for key in ("first_name", "last_name")).strip()
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"ok": True}  # not a message this bot reads; an error would make Telegram send it again
    if private and text and _limiter(request).allow(f"telegram:{bot.id}:{chat_id}", 20, 60):
        await queue_update(session, bot, update_id, chat_id, text, name)
    return {"ok": True}
