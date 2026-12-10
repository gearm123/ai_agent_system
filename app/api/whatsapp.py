"""Connect a company's WhatsApp number (Meta Cloud API), and receive its messages."""

from __future__ import annotations

import json
import logging
import secrets
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.meta_webhook import handshake, signed_body
from app.api.public_chat import _limiter
from app.api.widgets import _admin
from app.channels import whatsapp, whatsapp_coexist
from app.channels.voice_transfer import hours_problem
from app.channels.windowed import CHANNELS, queue_message
from app.db.models import Customer, WhatsAppChat, WhatsAppContact, WhatsAppNumber, Widget, new_id, utcnow
from app.deps import get_session, identify
from app.knowledge.sanitize import clean_text
from app.security.crypto import decrypt_text, encrypt_text

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/whatsapp", dependencies=[Depends(identify)])
webhook_router = APIRouter()

NOT_CONNECTED = CHANNELS["whatsapp"].missing

_ID = r"^\s*\d{5,32}\s*$"
_IGNORED_TYPES = {"reaction", "system"}  # not something a person expects an answer to


class NumberIn(BaseModel):
    phone_number_id: str = Field(pattern=_ID)
    waba_id: str = Field(pattern=_ID)
    widget_id: str = Field(min_length=1)
    token: str = Field(default="", max_length=1000)  # empty keeps the stored one
    app_secret: str = Field(default="", max_length=200)
    platform: bool = False  # use the platform's Meta app: no app secret or webhook of the company's own


class AnswersIn(BaseModel):
    answers: bool


class OutsideHoursIn(BaseModel):
    enabled: bool = False
    days: list[int]
    from_: str = Field(alias="from")
    to: str


class RulesIn(BaseModel):
    who: Literal["new", "all"]
    delay_minutes: int = Field(ge=0, le=720)
    quiet_hours: int = Field(ge=0, le=720)
    known_on_reply: bool = False
    outside_hours: OutsideHoursIn


async def _number(session: AsyncSession, company_id: str) -> WhatsAppNumber | None:
    return await session.scalar(select(WhatsAppNumber).where(WhatsAppNumber.company_id == company_id))


def _public(request: Request, row: WhatsAppNumber | None) -> dict:
    """The access token and the app secret never leave the server. The verify token is for pasting into Meta.

    A connection with no app secret of its own goes through the platform's Meta app.
    """
    settings = request.app.state.settings
    available = settings.meta_app_configured
    signup = settings.wa_signup_configured
    if row is None:
        return {"configured": False, "platform_available": available, "signup_available": signup}
    shared = {
        "configured": True,
        "platform": not row.app_secret_enc,
        "platform_available": available,
        "phone_number_id": row.phone_number_id,
        "waba_id": row.waba_id,
        "widget_id": row.widget_id,
        "display_number": row.display_number,
        "signup_available": signup,
        "coexistence": row.coexistence,
        "answers": row.answers,
        "removed": row.removed,
    }
    if row.coexistence:  # sync is null for a number connected before history was requested
        shared = {**shared, "rules": whatsapp_coexist.rules_of(row), "sync": row.sync}
    if not row.app_secret_enc:
        return shared
    return {
        **shared,
        "webhook_url": f"{settings.public_base_url.rstrip('/')}/public/whatsapp/{row.id}",
        "verify_token": decrypt_text(settings, row.verify_token_enc),
    }


async def _check(token: str, phone_number_id: str) -> str:
    """The number as Meta shows it, which also proves the token can use it."""
    try:
        found = await whatsapp.call(token, "GET", f"{phone_number_id}?fields=display_phone_number,verified_name")
    except whatsapp.WhatsAppError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return str(found.get("display_phone_number") or "")[:40]


@router.get("/{company_id}")
async def get_number(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    return _public(request, await _number(session, company_id))


@router.put("/{company_id}")
async def save_number(company_id: str, body: NumberIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    if await session.get(Customer, company_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    widget = await session.get(Widget, body.widget_id)
    if widget is None or widget.company_id != company_id:
        raise HTTPException(status_code=404, detail="Widget not found.")
    settings = request.app.state.settings
    row = await _number(session, company_id)
    if row is not None and row.coexistence:  # typing over it would mix a phone app number with manual credentials
        raise HTTPException(status_code=409, detail="Disconnect the WhatsApp number first.")
    token = body.token.strip() or (decrypt_text(settings, row.token_enc) if row else "")
    app_secret = body.app_secret.strip() or (decrypt_text(settings, row.app_secret_enc) if row else "")
    if body.platform:
        if not settings.meta_app_configured:
            raise HTTPException(status_code=400, detail="The platform Meta app is not configured on this server.")
        app_secret = ""
        if not token:
            raise HTTPException(status_code=400, detail="Paste the access token.")
    elif not token or not app_secret:
        raise HTTPException(status_code=400, detail="Paste the access token and the app secret.")
    phone_id, waba_id = body.phone_number_id.strip(), body.waba_id.strip()
    display = await _check(token, phone_id)
    taken = await session.scalar(
        select(WhatsAppNumber.id).where(WhatsAppNumber.phone_number_id == phone_id, WhatsAppNumber.company_id != company_id)
    )
    if taken:
        raise HTTPException(status_code=409, detail="This number is already connected to another company.")
    try:  # without this Meta sends the account's messages nowhere
        await whatsapp.call(token, "POST", f"{waba_id}/subscribed_apps")
    except whatsapp.WhatsAppError as exc:
        logger.warning("Could not subscribe to the WhatsApp account of company %s: %s", company_id, exc)
    if row is None:
        row = WhatsAppNumber(id=new_id(), company_id=company_id)
        session.add(row)
    if body.platform:
        row.verify_token_enc = ""
    elif not row.verify_token_enc:
        row.verify_token_enc = encrypt_text(settings, secrets.token_urlsafe(24))
    row.widget_id = widget.id
    row.phone_number_id = phone_id
    row.waba_id = waba_id
    row.token_enc = encrypt_text(settings, token)
    row.app_secret_enc = encrypt_text(settings, app_secret)
    row.display_number = display
    row.updated_at = utcnow()
    await session.commit()
    return _public(request, row)


@router.post("/{company_id}/test")
async def test_number(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    row = await _number(session, company_id)
    if row is None:
        raise HTTPException(status_code=404, detail=NOT_CONNECTED)
    display = await _check(decrypt_text(request.app.state.settings, row.token_enc), row.phone_number_id)
    return {"ok": True, "display_number": display}


@router.put("/{company_id}/answers")
async def set_answers(company_id: str, body: AnswersIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    row = await _number(session, company_id)
    if row is None:
        raise HTTPException(status_code=404, detail=NOT_CONNECTED)
    row.answers = body.answers
    row.updated_at = utcnow()
    await session.commit()
    return _public(request, row)


@router.put("/{company_id}/rules")
async def set_rules(company_id: str, body: RulesIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    row = await _number(session, company_id)
    if row is None:
        raise HTTPException(status_code=404, detail=NOT_CONNECTED)
    if not row.coexistence:
        raise HTTPException(status_code=409, detail="Answer rules are only for a number shared with the phone app.")
    rules = body.model_dump(by_alias=True)
    if problem := hours_problem({**rules["outside_hours"], "timezone": whatsapp_coexist.ZONE}):
        raise HTTPException(status_code=400, detail=problem)
    row.rules = rules
    row.updated_at = utcnow()
    await session.commit()
    return _public(request, row)


@router.delete("/{company_id}")
async def delete_number(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    row = await _number(session, company_id)
    if row is None:
        raise HTTPException(status_code=404, detail=NOT_CONNECTED)
    await session.execute(delete(WhatsAppChat).where(WhatsAppChat.bot_id == row.id))
    await session.execute(delete(WhatsAppContact).where(WhatsAppContact.bot_id == row.id))
    await session.delete(row)
    await session.commit()
    return {"deleted": True}


@webhook_router.get("/public/whatsapp/{config_id}")
async def verify(config_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> PlainTextResponse:
    return handshake(request, await session.get(WhatsAppNumber, config_id))


@webhook_router.post("/public/whatsapp/{config_id}")
async def webhook(
    config_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_hub_signature_256: str | None = Header(default=None),
) -> dict:
    """Check the signature and queue. The worker answers, so Meta is not kept waiting."""
    row = await session.get(WhatsAppNumber, config_id)
    raw = await signed_body(request, row, x_hub_signature_256)
    await receive(request, session, row, raw)
    return {"ok": True}


async def receive(request: Request, session: AsyncSession, row: WhatsAppNumber, raw: bytes) -> None:
    """Queue the messages of a signed body that are for this number, unless the agent does not answer on it.

    Not queued means no reply, read mark or handoff: the business answers in its phone app.
    """
    _log_other_fields(raw, row.company_id)
    if row.coexistence:
        await whatsapp_coexist.events(session, row, raw)
    if not row.answers:
        return
    for message_id, sender, text, name, at in _messages(raw, row.phone_number_id):
        if _limiter(request).allow(f"whatsapp:{row.id}:{sender}", 20, 60):
            delay = timedelta(minutes=whatsapp_coexist.rules_of(row)["delay_minutes"]) if row.coexistence else timedelta()
            await queue_message(session, "whatsapp", row, message_id, sender, text, name, at, delay)


def _log_other_fields(raw: bytes, company_id: str) -> None:
    """Anything but messages: read only for a number shared with the phone app."""
    try:
        fields = {str(change.get("field")) for entry in json.loads(raw)["entry"] for change in entry["changes"]}
    except (ValueError, KeyError, TypeError, AttributeError):
        return
    if other := sorted(fields - {"messages", "None"}):
        logger.info("WhatsApp %s events for company %s", ", ".join(other), company_id)


def _messages(raw: bytes, phone_number_id: str) -> list[tuple[str, str, str, str, int]]:
    """id, sender, text ("" when not text), profile name and time of each message for this number.

    Delivery receipts and anything unreadable are skipped: an error would only make Meta send it again.
    """
    found = []
    try:
        values = [
            change["value"]
            for entry in json.loads(raw)["entry"]
            for change in entry["changes"]
            if change.get("field", "messages") == "messages"  # history also carries "messages": old ones
        ]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []
    for value in values:
        try:
            if str(value["metadata"]["phone_number_id"]) != phone_number_id:
                continue
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name") for c in value.get("contacts") or []}
            for message in value.get("messages") or []:
                kind = message["type"]
                if kind in _IGNORED_TYPES:
                    continue
                sender = str(int(message["from"]))
                text = clean_text(str(message["text"]["body"])).strip() if kind == "text" else ""
                if kind == "text" and not text:
                    continue
                name = clean_text(str(names.get(message["from"]) or "")).strip()
                found.append((str(message["id"]), sender, text, name, int(message["timestamp"])))
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return found
