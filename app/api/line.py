"""Connect a company's LINE Messaging API channel, and receive its events."""

from __future__ import annotations

import json
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.public_chat import _limiter
from app.api.widgets import _admin
from app.channels import line, line_chat
from app.db.models import Customer, LineChat, LineConnection, Widget, new_id, utcnow
from app.deps import get_session, identify
from app.knowledge.sanitize import clean_text
from app.security.crypto import decrypt_text, encrypt_text

router = APIRouter(prefix="/line", dependencies=[Depends(identify)])
webhook_router = APIRouter()

WEBHOOK_PATH = "/public/line/webhook"
INBOUND_PER_HOUR = 30
MAX_BODY = 256_000


class ConnectionIn(BaseModel):
    channel_id: str = Field(pattern=r"^\s*\d{5,20}\s*$")
    channel_secret: str = Field(default="", max_length=200)  # empty keeps the stored one
    access_token: str = Field(default="", max_length=1000)  # empty keeps the stored one
    widget_id: str = Field(min_length=1)


def _public(request: Request, row: LineConnection | None) -> dict:
    """The channel secret and access token never leave the server."""
    url = request.app.state.settings.public_base_url.rstrip("/") + WEBHOOK_PATH
    shown = {"configured": row is not None, "webhook_url": url}
    if row is None:
        return shown
    return {**shown, "channel_id": row.channel_id, "bot_name": row.bot_name, "widget_id": row.widget_id}


async def _bot(session: AsyncSession, company_id: str, token: str) -> tuple[str, str]:
    """The bot's user id, which webhooks name as their destination, and its display name."""
    try:
        found = await line.call(token, "GET", "info")
    except line.LineError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    user_id = str(found.get("userId") or "")
    if not user_id:
        raise HTTPException(status_code=400, detail="LINE did not return the bot's details.")
    taken = await session.scalar(
        select(LineConnection.id).where(LineConnection.bot_user_id == user_id, LineConnection.company_id != company_id)
    )
    if taken:
        raise HTTPException(status_code=409, detail="This LINE account is already connected to another company.")
    return user_id, str(found.get("displayName") or "")[:100]


async def _connection(session: AsyncSession, company_id: str) -> LineConnection:
    row = await line_chat.connection_for(session, company_id)
    if row is None:
        raise HTTPException(status_code=404, detail=line_chat.NOT_CONNECTED)
    return row


@router.get("/{company_id}")
async def get_connection(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    return _public(request, await line_chat.connection_for(session, company_id))


@router.put("/{company_id}")
async def save_connection(
    company_id: str, body: ConnectionIn, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    await _admin(request, session, company_id)
    if await session.get(Customer, company_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    widget = await session.get(Widget, body.widget_id)
    if widget is None or widget.company_id != company_id:
        raise HTTPException(status_code=404, detail="Widget not found.")
    settings = request.app.state.settings
    row = await line_chat.connection_for(session, company_id)
    secret = body.channel_secret.strip() or (decrypt_text(settings, row.secret_enc) if row else "")
    token = body.access_token.strip() or (decrypt_text(settings, row.token_enc) if row else "")
    if not secret or not token:
        raise HTTPException(status_code=400, detail="Paste the channel secret and the channel access token.")
    user_id, name = await _bot(session, company_id, token)
    if row is None:
        row = LineConnection(id=new_id(), company_id=company_id)
        session.add(row)
    row.widget_id = widget.id
    row.channel_id = body.channel_id.strip()
    row.secret_enc = encrypt_text(settings, secret)
    row.token_enc = encrypt_text(settings, token)
    row.bot_user_id = user_id
    row.bot_name = name
    row.updated_at = utcnow()
    await session.commit()
    return _public(request, row)


@router.post("/{company_id}/test")
async def test_connection(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    row = await _connection(session, company_id)
    row.bot_user_id, row.bot_name = await _bot(session, company_id, decrypt_text(request.app.state.settings, row.token_enc))
    row.updated_at = utcnow()
    await session.commit()
    return _public(request, row)


@router.delete("/{company_id}")
async def delete_connection(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    row = await _connection(session, company_id)
    await session.execute(delete(LineChat).where(LineChat.bot_id == row.id))
    await session.delete(row)
    await session.commit()
    return {"deleted": True}


def _event(item: dict) -> tuple[str, str, dict] | None:
    """The event id, user id and job payload of one event the worker handles. Groups and rooms are ignored."""
    source = item.get("source") if isinstance(item.get("source"), dict) else {}
    kind = item.get("type")
    event_id = str(item.get("webhookEventId") or "")
    user_id = str(source.get("userId") or "")
    if source.get("type") != "user" or kind not in ("message", "follow", "unfollow") or item.get("mode") == "standby":
        return None
    if not event_id or not user_id or len(user_id) > 40:
        return None
    message = item.get("message") if isinstance(item.get("message"), dict) else {}
    text = clean_text(str(message.get("text") or "")).strip() if message.get("type") == "text" else ""
    return event_id, user_id, {"type": kind, "text": text, "reply_token": str(item.get("replyToken") or "")}


@webhook_router.post(WEBHOOK_PATH)
async def webhook(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """Find the company by the bot written to, check the signature and queue. The worker answers."""
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(status_code=413, detail="Too large.")
    try:
        body = json.loads(raw)
        destination = str(body.get("destination") or "")
        events = list(body.get("events") or [])
    except (ValueError, TypeError, AttributeError):
        return {}
    row = (
        await session.scalar(select(LineConnection).where(LineConnection.bot_user_id == destination))
        if destination else None
    )
    if row is None:
        return {}
    expected = line.signature(decrypt_text(request.app.state.settings, row.secret_enc), raw)
    if not secrets.compare_digest(request.headers.get("x-line-signature", "").encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Bad signature.")
    # Read before queueing: a duplicate's rollback expires the row.
    bot = LineConnection(id=row.id, company_id=row.company_id)
    for item in events:
        found = _event(item) if isinstance(item, dict) else None
        if found is None:
            continue
        event_id, user_id, payload = found
        if payload["type"] == "message" and not _limiter(request).allow(f"line:{bot.id}:{user_id}", INBOUND_PER_HOUR, 3600):
            continue
        await line_chat.queue_event(session, bot, event_id, user_id, payload)
    return {}
