"""Phone calls to a company's Twilio number, answered by the assistant in real time."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
from datetime import timedelta
from urllib.parse import parse_qsl
from xml.sax.saxutils import quoteattr

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.widgets import _admin
from app.channels import chat as shared
from app.channels import sms_chat, twilio, voice_call
from app.core import usage_limit
from app.db.models import TwilioConnection, VoiceCall, utcnow
from app.deps import get_session, identify
from app.knowledge.sanitize import clean_text
from app.security.crypto import decrypt_text

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/twilio", dependencies=[Depends(identify)])
webhook_router = APIRouter()

WEBHOOK_PATH = "/public/twilio/voice"
STREAM_PATH = "/public/twilio/voice/stream"
TOKEN_SECONDS = 60
START_SECONDS = 10
UNAVAILABLE = {
    "en": ('language="en-US"', "Sorry, we can't take your call right now. Please try again later."),
    "he": ('language="he-IL" voice="Google.he-IL-Standard-A"', "מצטערים, אין אפשרות לענות לשיחה כרגע. אפשר לנסות שוב מאוחר יותר."),
}


class VoiceIn(BaseModel):
    enabled: bool
    greeting: str = Field(default="", max_length=500)
    language: str = Field(pattern="^(en|he)$")
    voice: str = Field(max_length=40)


def _base(request: Request) -> str:
    return request.app.state.settings.public_base_url.rstrip("/")


def _public(request: Request, row: TwilioConnection) -> dict:
    return {
        "enabled": row.voice_enabled,
        "greeting": row.voice_greeting,
        "language": row.voice_language,
        "voice": row.voice_name,
        "voices": list(voice_call.VOICES),
        "webhook_url": _base(request) + WEBHOOK_PATH,
    }


async def _connection(session: AsyncSession, company_id: str) -> TwilioConnection:
    row = await sms_chat.connection_for(session, company_id)
    if row is None:
        raise HTTPException(status_code=404, detail=sms_chat.NOT_CONNECTED)
    return row


@router.get("/{company_id}/voice")
async def get_voice(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _admin(request, session, company_id)
    return _public(request, await _connection(session, company_id))


@router.put("/{company_id}/voice")
async def save_voice(
    company_id: str, body: VoiceIn, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    await _admin(request, session, company_id)
    row = await _connection(session, company_id)
    if body.voice not in voice_call.VOICES:
        raise HTTPException(status_code=400, detail="Unknown voice.")
    row.voice_enabled = body.enabled
    row.voice_greeting = clean_text(body.greeting).strip()
    row.voice_language = body.language
    row.voice_name = body.voice
    row.updated_at = utcnow()
    await session.commit()
    return _public(request, row)


def _twiml(inner: str) -> Response:
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><Response>{inner}</Response>', media_type="text/xml")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@webhook_router.post(WEBHOOK_PATH)
async def incoming_call(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    """Find the company by the number called, check the signature and connect the call to the media stream."""
    raw = await request.body()
    if len(raw) > 64_000:
        raise HTTPException(status_code=413, detail="Too large.")
    params = dict(parse_qsl(raw.decode("utf-8", errors="replace"), keep_blank_values=True))
    number = twilio.phone_number(params.get("To", ""))
    row = (
        await session.scalar(select(TwilioConnection).where(TwilioConnection.phone_number == number)) if number else None
    )
    if row is None:
        return _twiml("<Reject/>")
    settings = request.app.state.settings
    url = _base(request) + WEBHOOK_PATH + (f"?{request.url.query}" if request.url.query else "")
    expected = twilio.signature(decrypt_text(settings, row.token_enc), url, params)
    given = request.headers.get("x-twilio-signature", "")
    if not secrets.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Bad signature.")
    call_sid = params.get("CallSid", "")[:64]
    if not call_sid or not row.voice_enabled or await shared.widget_agent(session, row, request.app.state.agents) is None:
        return _twiml("<Reject/>")
    connection_id, language = row.id, row.voice_language
    if not settings.gemini_configured or await usage_limit.blocked(session, settings, row.company_id):
        attributes, text = UNAVAILABLE.get(language, UNAVAILABLE["en"])
        return _twiml(f"<Say {attributes}>{text.replace(chr(39), '&apos;')}</Say><Hangup/>")
    token = secrets.token_urlsafe(32)
    now = utcnow()
    await session.execute(
        delete(VoiceCall).where(VoiceCall.connection_id == connection_id, VoiceCall.expires_at < now - timedelta(days=1))
    )
    session.add(VoiceCall(
        connection_id=connection_id, call_sid=call_sid, caller=twilio.phone_number(params.get("From", "")),
        token_hash=_hash(token), expires_at=now + timedelta(seconds=TOKEN_SECONDS),
    ))
    await session.commit()
    stream = _base(request).replace("https://", "wss://", 1).replace("http://", "ws://", 1) + STREAM_PATH
    return _twiml(
        f'<Connect><Stream url={quoteattr(stream)}><Parameter name="token" value="{token}"/></Stream></Connect>'
    )


async def claim_token(session: AsyncSession, token: str, call_sid: str) -> tuple[str, str] | None:
    """Use a call's token, once and in time. Returns the connection id and the caller's number."""
    found = await session.scalar(select(VoiceCall).where(VoiceCall.token_hash == _hash(token)))
    if found is None or found.call_sid != call_sid:
        return None
    claimed = (found.connection_id, found.caller)
    now = utcnow()
    used = await session.execute(
        update(VoiceCall)
        .where(VoiceCall.id == found.id, VoiceCall.used_at.is_(None), VoiceCall.expires_at > now)
        .values(used_at=now)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return claimed if used.rowcount == 1 else None


async def _start(websocket: WebSocket) -> dict:
    """Twilio's "start" event, which carries the stream's parameters."""
    async with asyncio.timeout(START_SECONDS):
        for _ in range(3):
            message = json.loads(await websocket.receive_text())
            if message.get("event") == "start":
                return message["start"]
    return {}


@webhook_router.websocket(STREAM_PATH)
async def media_stream(websocket: WebSocket) -> None:
    app = websocket.app
    await websocket.accept()
    try:
        start = await _start(websocket)
        token = str((start.get("customParameters") or {}).get("token") or "")
        claimed = None
        if token:
            async with app.state.session_factory() as session:
                claimed = await claim_token(session, token, str(start.get("callSid") or ""))
        if claimed is None:
            await websocket.close(code=1008)
            return
        setup = await voice_call.prepare(
            app.state.session_factory, app.state.settings, app.state.agents,
            app.state.registry, *claimed,
        )
        if setup is not None:
            await voice_call.Call(
                websocket, str(start.get("streamSid") or ""), setup, factory=app.state.session_factory,
                gemini=app.state.gemini, registry=app.state.registry, agents=app.state.agents,
            ).run()
        await websocket.close()  # ends the call: nothing follows <Connect>
    except WebSocketDisconnect:
        pass
    except (TimeoutError, ValueError, KeyError):
        await websocket.close(code=1008)
    except RuntimeError:  # closed already by the other side
        logger.debug("Media stream already closed")
