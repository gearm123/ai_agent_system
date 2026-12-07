"""Connect a company's Facebook Page (and its Instagram account), and receive their messages."""

from __future__ import annotations

import json
import logging
import secrets

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.meta_webhook import handshake, signed_body
from app.api.public_chat import _limiter
from app.api.widgets import _admin
from app.channels import meta
from app.channels.windowed import CHANNELS, queue_message
from app.db.models import Customer, MetaChat, MetaPage, Widget, new_id, utcnow
from app.deps import get_session, identify
from app.knowledge.sanitize import clean_text
from app.security.crypto import decrypt_text, encrypt_text

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/meta", dependencies=[Depends(identify)])
webhook_router = APIRouter()

NOT_CONNECTED = CHANNELS["messenger"].missing
_OBJECTS = {"page": "messenger", "instagram": "instagram"}


class PageIn(BaseModel):
    page_id: str = Field(pattern=r"^\s*\d{5,32}\s*$")
    instagram_id: str = Field(default="", pattern=r"^\s*(\d{5,32}\s*)?$")
    widget_id: str = Field(min_length=1)
    token: str = Field(default="", max_length=1000)  # empty keeps the stored one
    app_secret: str = Field(default="", max_length=200)


async def _page(session: AsyncSession, company_id: str) -> MetaPage | None:
    return await session.scalar(select(MetaPage).where(MetaPage.company_id == company_id))


def _public(request: Request, row: MetaPage | None) -> dict:
    """The access token and the app secret never leave the server. The verify token is for pasting into Meta.

    A connection with no app secret of its own goes through the platform's Meta app.
    """
    settings = request.app.state.settings
    available = settings.meta_app_configured
    if row is None:
        return {"configured": False, "platform_available": available}
    shared = {
        "configured": True,
        "platform": not row.app_secret_enc,
        "platform_available": available,
        "page_id": row.page_id,
        "instagram_id": row.instagram_id or "",
        "widget_id": row.widget_id,
        "page_name": row.page_name,
    }
    if not row.app_secret_enc:
        return shared
    return {
        **shared,
        "webhook_url": f"{settings.public_base_url.rstrip('/')}/public/meta/{row.id}",
        "verify_token": decrypt_text(settings, row.verify_token_enc),
    }


async def _check(token: str, page_id: str, instagram_id: str | None) -> str:
    """The Page's name, which also proves the token can use it, and that the Instagram account is this Page's."""
    fields = "name,instagram_business_account" if instagram_id else "name"
    try:
        found = await meta.call(token, "GET", f"{page_id}?fields={fields}")
    except meta.MetaError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if instagram_id and str((found.get("instagram_business_account") or {}).get("id") or "") != instagram_id:
        raise HTTPException(status_code=400, detail="That Instagram account is not linked to this Page.")
    return str(found.get("name") or "")[:200]


@router.get("/{company_id}")
async def get_page(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    return _public(request, await _page(session, company_id))


@router.put("/{company_id}")
async def save_page(company_id: str, body: PageIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    if await session.get(Customer, company_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    widget = await session.get(Widget, body.widget_id)
    if widget is None or widget.company_id != company_id:
        raise HTTPException(status_code=404, detail="Widget not found.")
    settings = request.app.state.settings
    row = await _page(session, company_id)
    if row is not None and not row.app_secret_enc:
        raise HTTPException(status_code=409, detail="Disconnect the Facebook Page first.")
    token = body.token.strip() or (decrypt_text(settings, row.token_enc) if row else "")
    app_secret = body.app_secret.strip() or (decrypt_text(settings, row.app_secret_enc) if row else "")
    if not token or not app_secret:
        raise HTTPException(status_code=400, detail="Paste the access token and the app secret.")
    page_id, instagram_id = body.page_id.strip(), body.instagram_id.strip() or None
    name = await _check(token, page_id, instagram_id)
    taken = await session.scalar(
        select(MetaPage.id).where(MetaPage.page_id == page_id, MetaPage.company_id != company_id)
    )
    if taken:
        raise HTTPException(status_code=409, detail="This Page is already connected to another company.")
    try:  # without this Meta sends the Page's messages nowhere
        await meta.call(token, "POST", f"{page_id}/subscribed_apps?subscribed_fields=messages")
    except meta.MetaError as exc:
        logger.warning("Could not subscribe to the Facebook Page of company %s: %s", company_id, exc)
    if row is None:
        row = MetaPage(id=new_id(), company_id=company_id, verify_token_enc=encrypt_text(settings, secrets.token_urlsafe(24)))
        session.add(row)
    row.widget_id = widget.id
    row.page_id = page_id
    row.instagram_id = instagram_id
    row.token_enc = encrypt_text(settings, token)
    row.app_secret_enc = encrypt_text(settings, app_secret)
    row.page_name = name
    row.updated_at = utcnow()
    await session.commit()
    return _public(request, row)


@router.post("/{company_id}/test")
async def test_page(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    row = await _page(session, company_id)
    if row is None:
        raise HTTPException(status_code=404, detail=NOT_CONNECTED)
    token = decrypt_text(request.app.state.settings, row.token_enc)
    return {"ok": True, "page_name": await _check(token, row.page_id, row.instagram_id)}


@router.delete("/{company_id}")
async def delete_page(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    row = await _page(session, company_id)
    if row is None:
        raise HTTPException(status_code=404, detail=NOT_CONNECTED)
    if not row.app_secret_enc:  # stop Meta sending this Page's messages to the platform app
        try:
            token = decrypt_text(request.app.state.settings, row.token_enc)
            await meta.call(token, "DELETE", f"{row.page_id}/subscribed_apps")
        except meta.MetaError as exc:
            logger.warning("Could not unsubscribe the Facebook Page of company %s: %s", company_id, exc)
    await session.execute(delete(MetaChat).where(MetaChat.bot_id == row.id))
    await session.delete(row)
    await session.commit()
    return {"deleted": True}


@webhook_router.get("/public/meta/{config_id}")
async def verify(config_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> PlainTextResponse:
    return handshake(request, await session.get(MetaPage, config_id))


@webhook_router.post("/public/meta/{config_id}")
async def webhook(
    config_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_hub_signature_256: str | None = Header(default=None),
) -> dict:
    """Check the signature and queue. The worker answers, so Meta is not kept waiting."""
    row = await session.get(MetaPage, config_id)
    raw = await signed_body(request, row, x_hub_signature_256)
    await receive(request, session, row, raw)
    return {"ok": True}


async def receive(request: Request, session: AsyncSession, row: MetaPage, raw: bytes) -> None:
    """Queue the messages of a signed body that are for this Page or its Instagram account."""
    for channel, message_id, sender, text, at in _messages(raw, row):
        if _limiter(request).allow(f"{channel}:{row.id}:{sender}", 20, 60):
            await queue_message(session, channel, row, message_id, sender, text, "", at)


def _messages(raw: bytes, row: MetaPage) -> list[tuple[str, str, str, str, int]]:
    """channel, id, sender, text ("" when not text) and time of each message to this Page or its Instagram account.

    Echoes of our own messages, receipts, reactions and anything unreadable are skipped: an error would only make
    Meta send it again.
    """
    try:
        data = json.loads(raw)
        channel = _OBJECTS[data["object"]]
        entries = list(data["entry"])
    except (ValueError, KeyError, TypeError):
        return []
    ours = row.page_id if channel == "messenger" else row.instagram_id
    found = []
    for entry in entries:
        try:
            if not ours or str(entry["id"]) != ours:
                continue
            events = list(entry.get("messaging") or [])
        except (KeyError, TypeError, AttributeError):
            continue
        for event in events:
            try:
                message = event["message"]
                sender = str(int(event["sender"]["id"]))
                if message.get("is_echo") or message.get("is_deleted") or sender == ours:
                    continue
                text = clean_text(str(message.get("text") or "")).strip()
                found.append((channel, str(message["mid"]), sender, text, int(event["timestamp"]) // 1000))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    return found
