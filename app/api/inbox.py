"""Inbox for support and managers. A company key only sees its own company."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.conversations import _readable
from app.core.handoff import STAFF_ROLES, record_event, staff_member, waiting_seconds
from app.db.models import Conversation, Message, User, WhatsAppContact, WhatsAppNumber, utcnow
from app.channels import line_chat, sms_chat, twilio, whatsapp_coexist
from app.channels.chat import queue_reply
from app.channels.windowed import CHANNELS, window_open
from app.queue.jobs import SEND_KINDS
from app.db.repositories import add_message, list_messages
from app.deps import get_session, identify, require_actor
from app.security.crypto import decrypt_text
from app.schemas import ConversationDetail, ConversationOut, InboxItem, MessageOut, StaffReply

router = APIRouter(dependencies=[Depends(identify)])


async def _staff(session: AsyncSession, actor):
    if getattr(actor, "platform_admin", False):
        user = await session.get(User, actor.user_id)
        if user is not None and user.active:
            return user
    user = await staff_member(session, actor.customer_id, actor.user_id)
    if user is None or user.role not in STAFF_ROLES:
        raise HTTPException(status_code=403, detail="Support or manager role is required.")
    return user


@router.get("/inbox", response_model=list[InboxItem])
async def inbox(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> list[InboxItem]:
    actor = require_actor(request.state.actor)
    await _staff(session, actor)
    result = await session.execute(
        select(Conversation)
        .where(
            Conversation.customer_id == actor.customer_id,
            or_(
                Conversation.handled_by == "human",
                and_(Conversation.handled_by == "agent", Conversation.escalation_contact.is_not(None)),
            ),
        )
        .order_by(Conversation.escalated_at.asc())
    )
    rows = []
    for conversation in result.scalars():
        if conversation.handled_by != "human" and not _follow_up(conversation):
            continue
        rows.append(
            InboxItem(
                id=conversation.id,
                agent_name=conversation.agent_name,
                user_id=conversation.user_id,
                title=conversation.title,
                escalation_reason=conversation.escalation_reason,
                escalation_summary=conversation.escalation_summary,
                escalation_contact=conversation.escalation_contact,
                escalated_at=conversation.escalated_at,
                waiting_seconds=waiting_seconds(conversation.escalated_at),
                assigned_to=conversation.assigned_to,
                handled_by=conversation.handled_by,
            )
        )
    return rows


@router.get("/inbox/calls", response_model=list[InboxItem])
async def calls(request: Request, session: AsyncSession = Depends(get_session)) -> list[InboxItem]:
    """The latest phone calls, to read their transcripts."""
    actor = require_actor(request.state.actor)
    await _staff(session, actor)
    result = await session.execute(
        select(Conversation)
        .where(Conversation.customer_id == actor.customer_id, Conversation.channel == "voice")
        .order_by(Conversation.created_at.desc())
        .limit(100)
    )
    return [
        InboxItem(
            id=row.id, agent_name=row.agent_name, user_id=None, title=row.title, escalation_reason=None,
            escalation_summary=None, escalated_at=row.created_at, waiting_seconds=waiting_seconds(row.created_at),
            assigned_to=None, handled_by=row.handled_by,
        )
        for row in result.scalars()
    ]


class ContactIn(BaseModel):
    known: bool | None = None
    agent_off: bool | None = None


async def _shared_number(session: AsyncSession, company_id: str) -> WhatsAppNumber:
    number = await session.scalar(
        select(WhatsAppNumber).where(WhatsAppNumber.company_id == company_id, WhatsAppNumber.coexistence.is_(True))
    )
    if number is None:
        raise HTTPException(status_code=404, detail="This company has no number shared with the WhatsApp Business app.")
    return number


@router.get("/inbox/whatsapp", response_model=list[InboxItem])
async def whatsapp_chats(request: Request, session: AsyncSession = Depends(get_session)) -> list[InboxItem]:
    """The latest chats of a number shared with the owner's phone, the agent's and the owner's alike."""
    actor = require_actor(request.state.actor)
    await _staff(session, actor)
    number = await _shared_number(session, actor.customer_id)
    rows = list((await session.scalars(
        select(Conversation)
        .where(Conversation.customer_id == actor.customer_id, Conversation.channel == "whatsapp")
        .order_by(Conversation.updated_at.desc())
        .limit(100)
    )).all())
    names = {
        contact.phone: contact.name
        for contact in await session.scalars(
            select(WhatsAppContact).where(
                WhatsAppContact.bot_id == number.id,
                WhatsAppContact.phone.in_([row.channel_address or "" for row in rows]),
            )
        )
    }
    return [
        InboxItem(
            id=row.id, agent_name=row.agent_name, user_id=None,
            title=names.get(row.channel_address) or f"+{row.channel_address}", escalation_reason=None,
            escalation_summary=None, escalated_at=row.updated_at, waiting_seconds=waiting_seconds(row.updated_at),
            assigned_to=row.assigned_to, handled_by=row.handled_by,
        )
        for row in rows
    ]


async def _whatsapp_contact(request: Request, session: AsyncSession, conversation_id: str):
    actor = require_actor(request.state.actor)
    await _staff(session, actor)
    conversation = await _readable(session, actor, conversation_id)
    number = await _shared_number(session, actor.customer_id)
    if conversation.channel != "whatsapp" or not conversation.channel_address:
        raise HTTPException(status_code=404, detail="This is not a WhatsApp chat.")
    return number, conversation.channel_address


def _contact_out(number: WhatsAppNumber, phone: str, contact: WhatsAppContact | None) -> dict:
    return {
        "phone": phone,
        "name": contact.name if contact else "",
        "known": whatsapp_coexist.is_known(contact),
        "agent_off": bool(contact and contact.agent_off),
        "quiet_until": whatsapp_coexist.quiet_until(number, contact),
    }


@router.get("/conversations/{conversation_id}/whatsapp-contact")
async def read_contact(conversation_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    number, phone = await _whatsapp_contact(request, session, conversation_id)
    return _contact_out(number, phone, await whatsapp_coexist.contact_of(session, number, phone))


@router.put("/conversations/{conversation_id}/whatsapp-contact")
async def save_contact(
    conversation_id: str, body: ContactIn, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    number, phone = await _whatsapp_contact(request, session, conversation_id)
    contact = await whatsapp_coexist.contact_for(session, number, phone)
    if body.known is not None:
        contact.marked = body.known
    if body.agent_off is not None:
        contact.agent_off = body.agent_off
    await session.commit()
    return _contact_out(number, phone, contact)


@router.get("/conversations/{conversation_id}/recordings/{recording_sid}")
async def recording(
    conversation_id: str,
    recording_sid: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> StreamingResponse:
    """A voicemail, fetched with the company's Twilio account so staff need no Twilio login."""
    actor = require_actor(request.state.actor)
    await _staff(session, actor)
    conversation = await session.get(Conversation, conversation_id)
    missing = HTTPException(status_code=404, detail="Recording not found.")
    if conversation is None or conversation.customer_id != actor.customer_id or conversation.channel != "voice":
        raise missing
    if not twilio.RECORDING_SID.fullmatch(recording_sid):
        raise missing
    lines = await session.scalars(
        select(Message.content).where(Message.conversation_id == conversation.id, Message.type == "event")
    )
    # Earlier voicemails have only Twilio's address in the line.
    if not any(
        line.get("recording") == recording_sid or str(line.get("text", "")).endswith(f"/Recordings/{recording_sid}")
        for line in lines
    ):
        raise missing
    connection = await sms_chat.connection_for(session, actor.customer_id)
    if connection is None:
        raise missing
    token = decrypt_text(request.app.state.settings, connection.token_enc)
    try:
        audio = await twilio.recording(connection.account_sid, token, recording_sid)
    except twilio.TwilioError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return StreamingResponse(audio, media_type="audio/mpeg", headers={"Cache-Control": "private, no-store"})


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation_detail(
    conversation_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ConversationDetail:
    actor = require_actor(request.state.actor)
    conversation = await _readable(session, actor, conversation_id)
    messages = await list_messages(session, conversation.id)
    base = ConversationOut.model_validate(conversation, from_attributes=True)
    return ConversationDetail(
        **base.model_dump(),
        messages=[MessageOut.model_validate(row, from_attributes=True) for row in messages],
    )


@router.post("/conversations/{conversation_id}/claim", response_model=ConversationOut)
async def claim(
    conversation_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ConversationOut:
    actor = require_actor(request.state.actor)
    user = await _staff(session, actor)
    conversation = await _team_conversation(session, actor, conversation_id)
    if conversation.assigned_to == actor.user_id:
        return ConversationOut.model_validate(conversation, from_attributes=True)
    result = await session.execute(
        update(Conversation)
        .where(
            Conversation.id == conversation.id,
            Conversation.customer_id == actor.customer_id,
            Conversation.handled_by == "human",
            Conversation.assigned_to.is_(None),
        )
        .values(assigned_to=actor.user_id, updated_at=utcnow())
    )
    await session.commit()
    if result.rowcount != 1:
        raise HTTPException(status_code=409, detail="Someone else already claimed this conversation.")
    conversation.assigned_to = actor.user_id
    await record_event(session, conversation, f"Claimed by {user.name}.")
    await session.refresh(conversation)
    return ConversationOut.model_validate(conversation, from_attributes=True)


@router.post("/conversations/{conversation_id}/reply", response_model=MessageOut)
async def reply(
    conversation_id: str,
    body: StaffReply,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> MessageOut:
    actor = require_actor(request.state.actor)
    user = await _staff(session, actor)
    conversation = await _team_conversation(session, actor, conversation_id)
    if conversation.channel in CHANNELS and not await window_open(session, conversation):
        raise HTTPException(status_code=409, detail=CHANNELS[conversation.channel].closed)
    if conversation.channel == "sms" and await sms_chat.opted_out(session, conversation.customer_id, conversation.channel_address or ""):
        raise HTTPException(status_code=409, detail=sms_chat.OPTED_OUT)
    if conversation.channel == "line" and await line_chat.unfollowed(session, conversation.customer_id, conversation.channel_address or ""):
        raise HTTPException(status_code=409, detail=line_chat.UNFOLLOWED)
    message = await add_message(
        session,
        conversation_id=conversation.id,
        run_id=None,
        role="staff",
        type="text",
        content={"text": body.text, "author_id": user.id, "author_name": user.name},
        author_id=user.id,
    )
    out = MessageOut.model_validate(message, from_attributes=True)
    if conversation.channel == "whatsapp":  # delayed messages must not hold this reply back
        await whatsapp_coexist.release(session, conversation.customer_id, conversation.channel_address or "")
    if conversation.channel in SEND_KINDS:
        await queue_reply(session, conversation, body.text)
    return out


@router.post("/conversations/{conversation_id}/return-to-agent", response_model=ConversationOut)
async def return_to_agent(
    conversation_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ConversationOut:
    actor = require_actor(request.state.actor)
    await _staff(session, actor)
    conversation = await _team_conversation(session, actor, conversation_id)
    _settle(conversation)
    conversation.handled_by = "agent"
    conversation.assigned_to = None
    await record_event(session, conversation, "Returned to the agent.")
    await session.refresh(conversation)
    return ConversationOut.model_validate(conversation, from_attributes=True)


@router.post("/conversations/{conversation_id}/close", response_model=ConversationOut)
async def close_conversation(
    conversation_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ConversationOut:
    actor = require_actor(request.state.actor)
    await _staff(session, actor)
    conversation = await _readable(session, actor, conversation_id)
    if _follow_up(conversation):  # done with the request; the visitor's chat stays open with the agent
        _settle(conversation)
        await record_event(session, conversation, "Contact request closed by the team.")
        await session.refresh(conversation)
        return ConversationOut.model_validate(conversation, from_attributes=True)
    conversation = await _team_conversation(session, actor, conversation_id)
    _settle(conversation)
    conversation.handled_by = "closed"
    await record_event(session, conversation, "Closed by the team.")
    from app.core.webhooks import emit

    await emit(session, conversation.customer_id, "conversation.closed", {
        "conversation_id": conversation.id,
        "channel": conversation.channel,
        "link": f"/app/inbox?conversation={conversation.id}",
    })
    await session.refresh(conversation)
    return ConversationOut.model_validate(conversation, from_attributes=True)


@router.post("/conversations/{conversation_id}/release", response_model=ConversationOut)
async def release(
    conversation_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ConversationOut:
    actor = require_actor(request.state.actor)
    user = await _staff(session, actor)
    conversation = await _team_conversation(session, actor, conversation_id)
    if conversation.assigned_to not in {None, actor.user_id} and user.role not in {"manager", "admin", "platform_admin"}:
        raise HTTPException(status_code=403, detail="Only the assignee can release this conversation.")
    conversation.assigned_to = None
    await record_event(session, conversation, f"Released by {user.name}.")
    await session.refresh(conversation)
    return ConversationOut.model_validate(conversation, from_attributes=True)


@router.post("/conversations/{conversation_id}/note", response_model=MessageOut)
async def add_note(
    conversation_id: str,
    body: StaffReply,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> MessageOut:
    actor = require_actor(request.state.actor)
    user = await _staff(session, actor)
    conversation = await _team_conversation(session, actor, conversation_id)
    message = await add_message(
        session,
        conversation_id=conversation.id,
        run_id=None,
        role="staff",
        type="note",
        content={"text": body.text, "author_id": user.id, "author_name": user.name},
        author_id=user.id,
    )
    return MessageOut.model_validate(message, from_attributes=True)


@router.post("/conversations/{conversation_id}/suggest-reply")
async def suggest_reply(
    conversation_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.core.runner import run_agent

    actor = require_actor(request.state.actor)
    await _staff(session, actor)
    conversation = await _team_conversation(session, actor, conversation_id)
    agent = request.app.state.agents.get(conversation.agent_name)
    if agent is None:
        raise HTTPException(status_code=404, detail="This chat is not available.")
    lines = []
    if conversation.escalation_summary:
        lines.append(conversation.escalation_summary)
    for message in await list_messages(session, conversation.id):
        if message.role in {"user", "model", "staff"} and message.type == "text":
            lines.append(str((message.content or {}).get("text") or ""))
    task = "Draft a short reply to the customer. Return only the reply.\n\n" + "\n".join(lines[-8:])
    try:
        result = await run_agent(
            session=session,
            agent=agent,
            settings=request.app.state.settings,
            registry=request.app.state.registry,
            gemini=request.app.state.gemini,
            agents=request.app.state.agents,
            customer_id=actor.customer_id,
            conversation_id=None,
            user_id=actor.user_id,
            message=None,
            task=task,
            context={},
            trigger="task",
            parent_conversation_id=conversation.id,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail="A suggestion could not be drafted.") from exc
    return {"text": result.reply}


def _follow_up(conversation: Conversation) -> bool:
    """A contact request waiting in the Inbox while the agent keeps the chat."""
    return conversation.handled_by == "agent" and bool((conversation.escalation_contact or {}).get("follow_up"))


def _settle(conversation: Conversation) -> None:
    if conversation.escalation_contact:
        conversation.escalation_contact = {**conversation.escalation_contact, "follow_up": False}


async def _team_conversation(session: AsyncSession, actor, conversation_id: str) -> Conversation:
    conversation = await _readable(session, actor, conversation_id)
    if conversation.handled_by != "human":
        raise HTTPException(status_code=409, detail="This conversation is not with the team.")
    return conversation
