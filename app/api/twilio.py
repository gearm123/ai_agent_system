"""Connect a company's Twilio account and number, and receive its text messages."""

from __future__ import annotations

import secrets
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.public_chat import _limiter
from app.api.widgets import _admin
from app.channels import sms_chat, twilio
from app.db.models import Customer, SmsChat, TwilioConnection, VoiceCall, Widget, new_id, utcnow
from app.deps import get_session, identify
from app.knowledge.sanitize import clean_text
from app.security.crypto import decrypt_text, encrypt_text

router = APIRouter(prefix="/twilio", dependencies=[Depends(identify)])
webhook_router = APIRouter()

WEBHOOK_PATH = "/public/twilio/sms"
EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'
INBOUND_PER_HOUR = 20


class ConnectionIn(BaseModel):
    account_sid: str = Field(pattern=r"^\s*AC[0-9a-zA-Z]{32}\s*$")
    auth_token: str = Field(default="", max_length=200)  # empty keeps the stored one
    phone_number: str = Field(min_length=1, max_length=40)
    widget_id: str = Field(min_length=1)


def _webhook_url(request: Request) -> str:
    return request.app.state.settings.public_base_url.rstrip("/") + WEBHOOK_PATH


def _public(request: Request, row: TwilioConnection | None) -> dict:
    """The auth token never leaves the server."""
    shown = {"configured": row is not None, "webhook_url": _webhook_url(request)}
    if row is None:
        return shown
    return {**shown, "account_sid": row.account_sid, "phone_number": row.phone_number, "widget_id": row.widget_id}


async def _check(account_sid: str, token: str, number: str) -> None:
    """The credentials work, and the number is this account's and can send texts."""
    try:
        found = await twilio.call(account_sid, token, "GET", "IncomingPhoneNumbers.json", {"PhoneNumber": number})
    except twilio.TwilioError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    numbers = [item for item in found.get("incoming_phone_numbers") or [] if item.get("phone_number") == number]
    if not numbers:
        raise HTTPException(status_code=400, detail="This number is not in the Twilio account.")
    if not (numbers[0].get("capabilities") or {}).get("sms"):
        raise HTTPException(status_code=400, detail="This number cannot send SMS.")


@router.get("/{company_id}")
async def get_connection(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    return _public(request, await sms_chat.connection_for(session, company_id))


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
    row = await sms_chat.connection_for(session, company_id)
    token = body.auth_token.strip() or (decrypt_text(settings, row.token_enc) if row else "")
    if not token:
        raise HTTPException(status_code=400, detail="Paste the auth token.")
    number = twilio.phone_number(body.phone_number)
    if not number:
        raise HTTPException(status_code=400, detail="Write the number in international form, such as +972501234567.")
    sid = body.account_sid.strip()
    await _check(sid, token, number)
    taken = await session.scalar(
        select(TwilioConnection.id).where(TwilioConnection.phone_number == number, TwilioConnection.company_id != company_id)
    )
    if taken:
        raise HTTPException(status_code=409, detail="This number is already connected to another company.")
    if row is None:
        row = TwilioConnection(id=new_id(), company_id=company_id)
        session.add(row)
    row.widget_id = widget.id
    row.account_sid = sid
    row.token_enc = encrypt_text(settings, token)
    row.phone_number = number
    row.updated_at = utcnow()
    await session.commit()
    return _public(request, row)


@router.post("/{company_id}/test")
async def test_connection(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    row = await sms_chat.connection_for(session, company_id)
    if row is None:
        raise HTTPException(status_code=404, detail=sms_chat.NOT_CONNECTED)
    await _check(row.account_sid, decrypt_text(request.app.state.settings, row.token_enc), row.phone_number)
    return {"ok": True, "phone_number": row.phone_number}


@router.delete("/{company_id}")
async def delete_connection(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """Opt-outs stay: they still apply if a number is connected again."""
    await _admin(request, session, company_id)
    row = await sms_chat.connection_for(session, company_id)
    if row is None:
        raise HTTPException(status_code=404, detail=sms_chat.NOT_CONNECTED)
    await session.execute(delete(SmsChat).where(SmsChat.bot_id == row.id))
    await session.execute(delete(VoiceCall).where(VoiceCall.connection_id == row.id))
    await session.delete(row)
    await session.commit()
    return {"deleted": True}


def _twiml() -> Response:
    return Response(EMPTY_TWIML, media_type="text/xml")


@webhook_router.post(WEBHOOK_PATH)
async def webhook(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    """Find the company by the number written to, check the signature and queue. The worker answers."""
    raw = await request.body()
    if len(raw) > 64_000:
        raise HTTPException(status_code=413, detail="Too large.")
    params = dict(parse_qsl(raw.decode("utf-8", errors="replace"), keep_blank_values=True))
    number = twilio.phone_number(params.get("To", ""))
    row = (
        await session.scalar(select(TwilioConnection).where(TwilioConnection.phone_number == number)) if number else None
    )
    if row is None:
        return _twiml()
    url = _webhook_url(request) + (f"?{request.url.query}" if request.url.query else "")
    expected = twilio.signature(decrypt_text(request.app.state.settings, row.token_enc), url, params)
    given = request.headers.get("x-twilio-signature", "")
    if not secrets.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Bad signature.")
    sender = twilio.phone_number(params.get("From", ""))
    sid = params.get("MessageSid", "")
    text = clean_text(params.get("Body", "")).strip()
    if not sender or not sid or sender == number:
        return _twiml()
    # STOP is never dropped by the rate limit.
    if sms_chat.keyword(text) == "stop" or _limiter(request).allow(f"sms:{row.id}:{sender}", INBOUND_PER_HOUR, 3600):
        await sms_chat.queue_message(session, row, sid, sender, text)
    return _twiml()
