"""Phone calls to a company's Twilio number, answered by the assistant in real time."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
from datetime import datetime, timedelta
from urllib.parse import parse_qsl
from xml.sax.saxutils import quoteattr

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.widgets import _admin
from app.channels import chat as shared
from app.channels import sms_chat, twilio, voice_call, voice_transfer
from app.companies import load_company, overlay
from app.core import handoff, usage_limit
from app.db.models import Conversation, TwilioConnection, VoiceCall, utcnow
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
BUSY = {
    "en": "All lines are busy. Please try again shortly.",
    "he": "כל הקווים תפוסים. אנא נסו שוב בעוד זמן קצר.",
}


class VoiceIn(BaseModel):
    enabled: bool
    greeting: str = Field(default="", max_length=500)
    language: str = Field(pattern="^(en|he)$")
    voice: str = Field(max_length=40)
    # Left out means unchanged.
    transfer_numbers: list[str] | None = Field(default=None, max_length=10)
    hours: dict | None = None
    ring_seconds: int | None = Field(default=None, ge=5, le=60)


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
        "transfer_numbers": list(row.voice_transfer_numbers or []),
        "hours": voice_transfer.hours_of(row.voice_hours),
        "ring_seconds": row.voice_ring_seconds,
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
    if body.transfer_numbers is not None:
        numbers = [twilio.phone_number(value) for value in body.transfer_numbers if value.strip()]
        if "" in numbers:
            raise HTTPException(status_code=400, detail="Write each number in international form, such as +972501234567.")
        if row.phone_number in numbers:
            raise HTTPException(status_code=400, detail="The company's own number cannot be a transfer number.")
        row.voice_transfer_numbers = numbers
    if body.hours is not None:
        hours = voice_transfer.hours_of(body.hours)
        if problem := voice_transfer.hours_problem(hours):
            raise HTTPException(status_code=400, detail=problem)
        row.voice_hours = {key: hours[key] for key in voice_transfer.DEFAULT_HOURS}
    if body.ring_seconds is not None:
        row.voice_ring_seconds = body.ring_seconds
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


async def _signed(request: Request, session: AsyncSession, row: TwilioConnection) -> dict[str, str]:
    """The form fields of a request that really came from Twilio."""
    raw = await request.body()
    if len(raw) > 64_000:
        raise HTTPException(status_code=413, detail="Too large.")
    params = dict(parse_qsl(raw.decode("utf-8", errors="replace"), keep_blank_values=True))
    url = _base(request) + request.url.path + (f"?{request.url.query}" if request.url.query else "")
    expected = twilio.signature(decrypt_text(request.app.state.settings, row.token_enc), url, params)
    given = request.headers.get("x-twilio-signature", "")
    if not secrets.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Bad signature.")
    return params


async def _lines_busy(session: AsyncSession, settings, connection_id: str, call_sid: str, now: datetime) -> bool:
    """Calls the assistant is on, or is about to be. One that never reported its end stops counting by itself."""
    cap = settings.voice_max_concurrent
    if cap <= 0:
        return False
    longest = now - timedelta(minutes=settings.voice_max_minutes + 2)
    active = await session.scalar(
        select(func.count()).select_from(VoiceCall).where(
            VoiceCall.connection_id == connection_id, VoiceCall.call_sid != call_sid, VoiceCall.ended_at.is_(None),
            or_(and_(VoiceCall.used_at.is_(None), VoiceCall.expires_at > now), VoiceCall.used_at > longest),
        )
    )
    return active >= cap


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
    # Counting and adding happen together, so calls arriving at once do not all get in.
    lock = getattr(request.app.state, "voice_lock", None)
    if lock is None:
        lock = request.app.state.voice_lock = asyncio.Lock()
    async with lock:
        now = utcnow()
        if await _lines_busy(session, settings, connection_id, call_sid, now):
            attributes = voice_transfer.SAY.get(language, voice_transfer.SAY["en"])
            return _twiml(f"<Say {attributes}>{BUSY.get(language, BUSY['en'])}</Say><Hangup/>")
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


async def _set_call(app, call_id: str, **values) -> None:
    async with app.state.session_factory() as session:
        await session.execute(update(VoiceCall).where(VoiceCall.id == call_id).values(**values))
        await session.commit()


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
        call_sid = str(start.get("callSid") or "")
        async with app.state.session_factory() as session:
            call_id = await session.scalar(select(VoiceCall.id).where(VoiceCall.token_hash == _hash(token)))
        try:
            setup = await voice_call.prepare(
                app.state.session_factory, app.state.settings, app.state.agents,
                app.state.registry, *claimed,
            )
            if setup is not None:
                await _set_call(app, call_id, conversation_id=setup.conversation_id)
                await voice_call.Call(
                    websocket, str(start.get("streamSid") or ""), setup, factory=app.state.session_factory,
                    gemini=app.state.gemini, registry=app.state.registry, agents=app.state.agents,
                    call_id=call_id, call_sid=call_sid,
                ).run()
        finally:
            await _set_call(app, call_id, ended_at=utcnow())
        await websocket.close()  # ends the call: nothing follows <Connect>
    except WebSocketDisconnect:
        pass
    except (TimeoutError, ValueError, KeyError):
        await websocket.close(code=1008)
    except RuntimeError:  # closed already by the other side
        logger.debug("Media stream already closed")


async def _callback(request: Request, session: AsyncSession) -> tuple[VoiceCall, TwilioConnection, dict[str, str]]:
    """A later request about a call, which names the call in its address."""
    call = await session.get(VoiceCall, request.query_params.get("c", "")[:36])
    row = await session.get(TwilioConnection, call.connection_id) if call else None
    if row is None:
        raise HTTPException(status_code=404, detail="Unknown call.")
    return call, row, await _signed(request, session, row)


async def _outcome(
    session: AsyncSession, call: VoiceCall, text: str, extra: dict | None = None
) -> Conversation | None:
    """Write what happened into the call's transcript."""
    conversation = await session.get(Conversation, call.conversation_id) if call.conversation_id else None
    if conversation is not None:
        await handoff.record_event(session, conversation, text, extra=extra)
        conversation.updated_at = utcnow()
        await session.commit()
    return conversation


@webhook_router.post(voice_transfer.WHISPER_PATH)
async def whisper(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    """Played to the staff member before the caller is connected."""
    call, row, _params = await _callback(request, session)
    return _twiml(voice_transfer.say(row.voice_language, "whisper", summary=call.summary))


@webhook_router.post(voice_transfer.DIALED_PATH)
async def dialed(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    """One staff number was tried: finish, try the next one, or offer a voicemail."""
    call, row, params = await _callback(request, session)
    numbers = list(row.voice_transfer_numbers or [])
    given = request.query_params.get("i", "")
    index = int(given) if given.isdigit() else 0
    number = numbers[index] if index < len(numbers) else "the team"
    if params.get("DialCallStatus") in ("completed", "answered"):
        await _outcome(session, call, f"Transferred to {number}")
        return _twiml("<Hangup/>")
    await _outcome(session, call, f"No answer from {number}")
    base = _base(request)
    if index + 1 < len(numbers):
        return _twiml(voice_transfer.dial(base, call.id, numbers, index + 1, row.phone_number, row.voice_ring_seconds))
    return _twiml(voice_transfer.offer(base, call.id, row.voice_language))


@webhook_router.post(voice_transfer.OFFER_PATH)
async def voicemail_choice(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    call, row, params = await _callback(request, session)
    if params.get("Digits") != "1":
        return _twiml("<Hangup/>")
    return _twiml(voice_transfer.record(_base(request), call.id, row.voice_language))


@webhook_router.post(voice_transfer.RECORDED_PATH)
async def recorded(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    _call, row, _params = await _callback(request, session)
    return _twiml(voice_transfer.say(row.voice_language, "thanks") + "<Hangup/>")


@webhook_router.post(voice_transfer.RECORDING_PATH)
async def recording_ready(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    """The voicemail exists, even when the caller hung up while leaving it: attach it and tell the team, once."""
    call, row, params = await _callback(request, session)
    url = params.get("RecordingUrl", "")
    if params.get("RecordingStatus", "completed") != "completed" or not url.startswith("https://"):
        return _twiml("")
    claimed = await session.execute(
        update(VoiceCall).where(VoiceCall.id == call.id, VoiceCall.voicemail_url.is_(None)).values(voicemail_url=url)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    if claimed.rowcount != 1:
        return _twiml("")
    company_id, caller, summary = row.company_id, call.caller, call.summary
    seconds = params.get("RecordingDuration", "")
    length = f" ({seconds}s)" if seconds.isdigit() else ""
    # Staff play it through the app, so the line keeps the recording's id and not Twilio's address.
    sid = url.rsplit("/", 1)[-1]
    extra = {"recording": sid} if twilio.RECORDING_SID.fullmatch(sid) else None
    conversation = await _outcome(session, call, f"Voicemail left{length}", extra)
    if conversation is None:
        return _twiml("")
    settings = request.app.state.settings
    bound = overlay(settings, await load_company(session, settings, company_id))
    await handoff.pass_to_team(
        session, conversation, reason="Voicemail from a phone call", summary=summary, settings=bound,
        contact={"name": "Caller", "contact": caller} if caller else None,
    )
    await session.commit()
    return _twiml("")
