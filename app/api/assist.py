"""Personal access keys, and the /assist call a browser extension makes with one."""

from __future__ import annotations

import base64
import binascii
import logging
from dataclasses import replace
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.drafts import AGENT, Mode, _payload, ThreadMessage, _staff, delete_card, kind_of, queue_draft, reopen_if_she_wrote, split_mode, strip_tags, texting, thread_title
from app.api.staff_app import _allowed_agent, _ready
from app.companies.keys import find_key, issue_key
from app.core.claims import COULDNT, has_profile_facts, sources_text, unsupported_facts
from app.core.match_thread import briefing, merge, stamp, strip_contacts, without_contacts
from app.core.run_log import record_event
from app.core.runner import run_agent
from app.db.models import CompanyKey, Conversation, Draft, MemoryNote, User
from app.db.repositories import create_conversation, customer_agent_names, list_messages
from app.deps import Actor, get_session, identify
from app.staff.access import PLATFORM_ROLE
from app.tools.input_documents import IMAGE_MAX_BYTES

logger = logging.getLogger(__name__)

staff_router = APIRouter(prefix="/staff/access-keys", dependencies=[Depends(identify)])
router = APIRouter()
drafts_router = APIRouter(prefix="/staff/drafts", dependencies=[Depends(identify)])


async def _own_keys(session: AsyncSession, actor: Actor) -> list[CompanyKey]:
    result = await session.execute(
        select(CompanyKey)
        .where(CompanyKey.customer_id == actor.customer_id, CompanyKey.user_id == actor.user_id)
        .order_by(CompanyKey.created_at.desc())
    )
    return list(result.scalars().all())


async def _admin(request: Request, session: AsyncSession) -> Actor:
    actor, _user = await _ready(request, session, "admin")
    if not actor.customer_id:
        raise HTTPException(status_code=400, detail="Choose a company.")
    return actor


@staff_router.get("")
async def list_keys(request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    actor = await _admin(request, session)
    return [
        {"id": row.id, "prefix": row.prefix, "created_at": row.created_at.isoformat() if row.created_at else ""}
        for row in await _own_keys(session, actor)
    ]


@staff_router.post("")
async def create_key(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    actor = await _admin(request, session)
    return {"key": await issue_key(session, actor.customer_id, actor.user_id, personal=True)}


@staff_router.delete("/{key_id}")
async def revoke_key(key_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    actor = await _admin(request, session)
    row = await session.get(CompanyKey, key_id)
    if row is None or row.customer_id != actor.customer_id or row.user_id != actor.user_id:
        raise HTTPException(status_code=404, detail="Access key not found.")
    await session.delete(row)
    await session.commit()
    return {"revoked": True}


# What the coach is told about a Bumble chat in these states. Other states add nothing.
BUMBLE_STATES = {
    "CAN_OPEN": "Write an opener using your usual opener approach. It is a single message she must reply to before he "
    "can write again, so make it count: specific to her profile and easy to answer.",
    "OPENING_MOVE": "She set an opening question. Answer it naturally and open the conversation.",
    "HER_FIRST": "She made the first move. Reply to her first message using your usual reply approach.",
}


class AssistIn(BaseModel):
    agent: str = "dating-coach"
    thread_key: str = Field(min_length=1, max_length=500)
    request: str = Field(default="Suggest a reply", max_length=4000)
    image_png_base64: str | None = None
    text: str | None = Field(default=None, max_length=20_000)
    create_draft: bool = False
    her_name: str = Field(default="", max_length=200)
    her_last_messages: str | None = Field(default=None, max_length=20_000)
    # The chat as the page shows it, oldest first. Omit when it was not read; [] means it is empty.
    messages: list[ThreadMessage] | None = Field(default=None, max_length=1000)
    # Her profile is being shared: nothing about the chat is asked, and the answer says if her card was saved.
    profile: bool = False
    # Write this draft in this mode.
    mode: Mode | None = None
    # Sent by the Android app. Only platform "bumble" changes anything.
    platform: str | None = Field(default=None, max_length=50)
    bumble_state: str | None = Field(default=None, max_length=50)
    opening_move_question: str | None = Field(default=None, max_length=2000)


NEED_PROFILE = "📄 Need her profile"


def _no_draft_reason(state: str, record: list[dict]) -> str | None:
    """Why there is nothing to write on Bumble, or None. A message of hers that is unanswered is always answered."""
    if state == "EXPIRED":
        return "this match has expired"
    if record and not record[-1]["mine"]:
        return None
    if state == "WAITING_FOR_HER":
        return "it is her move, she has to write first"
    if state == "MY_OPENER_SENT" or (record and state not in BUMBLE_STATES):
        return "waiting for her reply to your message"
    return None


def _bumble_context(state: str, question: str) -> str:
    """What to write in this Bumble state. The state settles who may write; tone stays with the core playbook."""
    lines = [
        f"Bumble state: {state}. He can write now, so do not answer that it is her move.",
        BUMBLE_STATES[state],
    ]
    if state == "OPENING_MOVE" and question:
        lines.append(f"Her opening question: {question}")
    lines.append("The core playbook still wins on tone.")
    return "\n".join(lines)


async def _last_mode(session: AsyncSession, conversation_id: str) -> str | None:
    """The mode of the coach's latest reply in this chat."""
    for message in reversed(await list_messages(session, conversation_id)):
        if message.role == "model" and message.type == "text":
            return split_mode(str((message.content or {}).get("text", "")))[0]
    return None


async def _card_text(session: AsyncSession, customer_id: str, user_id: str, thread_key: str) -> str:
    """Her match card, or an empty text."""
    if not thread_key.strip():
        return ""
    result = await session.execute(
        select(MemoryNote.content)
        .where(
            MemoryNote.customer_id == customer_id,
            MemoryNote.agent_name == AGENT,
            MemoryNote.active.is_(True),
            or_(MemoryNote.user_id == user_id, MemoryNote.user_id.is_(None)),
            func.lower(MemoryNote.key) == func.lower(f"Match {thread_key}".strip()[:200]),
        )
        .order_by(MemoryNote.created_at.desc())
        .limit(1)
    )
    return result.scalar() or ""


async def _write_once(request: Request, session: AsyncSession, agent, customer_id: str, user_id: str, conversation_id: str,
                      message: str, documents: list, required: str | None, previous: str | None):
    """Run the coach. Two Playful replies in a row are not allowed: one is asked again in Genuine mode."""
    asked = required
    for attempt in range(2):
        text = message
        if asked:
            text += f"\n\nRequired mode for this reply: {asked}."
        elif previous == "Playful":
            text += "\n\nYour previous reply was Playful, so this one must not be."
        result = await run_agent(
            session=session,
            agent=agent,
            settings=request.app.state.settings,
            registry=request.app.state.registry,
            gemini=request.app.state.gemini,
            agents=request.app.state.agents,
            customer_id=customer_id,
            conversation_id=conversation_id,
            user_id=user_id,
            message=text,
            task=None,
            documents=documents,
            context={},
            trigger="chat",
        )
        mode, reason, reply = split_mode(result.reply)
        reply = strip_tags(reply)
        if kind_of(reply, False) in ("reply", "opener"):
            reply = texting(reply)  # tagged notes and reports are left as written
        if not (mode == "Playful" and previous == "Playful" and not required and attempt == 0 and result.status == "completed"):
            return result, mode, reason, reply
        asked, previous = "Genuine", None
    return result, mode, reason, reply


async def _write(request: Request, session: AsyncSession, agent, customer_id: str, user_id: str, conversation_id: str,
                 message: str, documents: list, required: str | None, previous: str | None,
                 thread_key: str = "", profile: str = "", question: str = ""):
    """The coach's message, checked against what is known about her.

    A message that states a fact about her that her profile, her card and her messages do not is written again once,
    with that fact forbidden. If it still states one, the answer is COULDNT. Each check is logged as a run event.
    """
    # Only a chat in the staff app may replace a draft: an automation never does.
    agent = replace(agent, tools=[name for name in agent.tools if name != "save_draft"])
    result, mode, reason, reply = await _write_once(request, session, agent, customer_id, user_id, conversation_id, message, documents, required, previous)
    gemini = request.app.state.gemini
    for attempt in range(2):
        if result.status != "completed" or kind_of(reply, False) not in ("reply", "opener"):
            return result, mode, reason, reply
        conversation = await session.get(Conversation, conversation_id)
        sources = sources_text(
            profile=profile,
            card=await _card_text(session, customer_id, user_id, thread_key),
            record=(conversation.match_thread if conversation else None) or [],
            question=question,
        )
        facts, outcome = await unsupported_facts(gemini, reply, sources)
        logger.info("Fact check %s (attempt %s, thread %s): %s", outcome, attempt + 1, thread_key, facts)
        await record_event(session, run_id=result.run_id, conversation_id=conversation_id, seq=900 + attempt,
                           kind="fact_check", detail={"outcome": outcome, "unsupported": facts, "attempt": attempt + 1})
        if not facts:
            return result, mode, reason, reply
        if attempt == 1:
            return result, None, "", COULDNT
        forbidden = "; ".join(facts)
        message += (
            f"\n\nYour last message stated something about her that is not in her profile, her card or her messages. "
            f"Forbidden, never mention it: {forbidden}. Write the message again using only what is known about her."
        )
        result, mode, reason, reply = await _write_once(request, session, agent, customer_id, user_id, conversation_id, message, documents, required, previous)
    return result, mode, reason, reply


class RegenerateIn(BaseModel):
    mode: Mode


@drafts_router.post("/{draft_id}/regenerate")
async def regenerate(draft_id: str, body: RegenerateIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """Another draft for a pending one, written in the mode asked for. It replaces the pending text."""
    actor = await _staff(request, session)
    row = await session.get(Draft, draft_id)
    if row is None or row.company_id != actor.customer_id or row.user_id != actor.user_id:
        raise HTTPException(status_code=404, detail="Draft not found.")
    if row.status not in ("pending", "approved") or row.kind not in ("reply", "opener"):
        raise HTTPException(status_code=409, detail=f"This draft is {row.status}.")
    conversation = await session.get(Conversation, row.conversation_id)
    agent = request.app.state.agents.get(AGENT)
    if conversation is None or agent is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    message = f"Platform: {row.platform}\nSuggest another {'opener' if row.kind == 'opener' else 'reply'}, clearly different from this draft: {row.draft_text[:1000]}"
    if conversation.match_thread:
        message += f"\n\n{briefing(conversation.match_thread)}"
    message += f"\n\nThread: {row.thread_key}"
    result, mode, reason, reply = await _write(request, session, agent, actor.customer_id, actor.user_id, conversation.id, message, [], body.mode, None,
                                                       thread_key=row.thread_key, profile=row.her_last_messages or "")
    kind = kind_of(reply, row.kind == "opener") if result.status == "completed" else None
    await session.refresh(row)
    if not kind or row.status not in ("pending", "approved"):
        raise HTTPException(status_code=409, detail=reply.strip() if reply.startswith("⚠") else "The coach made no new draft.")
    # A new text is never covered by an earlier approval.
    row.status, row.approved_text, row.approved_hash = "pending", None, None
    row.draft_text, row.kind, row.mode, row.mode_reason = reply.strip(), kind, mode or body.mode, reason or None
    await session.commit()
    return _payload(row)


def _image(data: str) -> list[dict]:
    too_large = HTTPException(status_code=413, detail="The image is larger than 7 MB.")
    if len(data) > IMAGE_MAX_BYTES * 4 // 3 + 4:
        raise too_large
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="The image is not valid base64.") from exc
    if len(raw) > IMAGE_MAX_BYTES:
        raise too_large
    return [{"name": "screenshot.png", "mime_type": "image/png", "data_base64": data}]


async def _thread(
    session: AsyncSession, customer_id: str, user_id: str, agent: str, thread_key: str, messages: list | None = None
) -> Conversation:
    """The user's one conversation for this thread. A closed one gives its key to a new one."""
    result = await session.execute(
        select(Conversation).where(
            Conversation.customer_id == customer_id,
            Conversation.user_id == user_id,
            Conversation.thread_key == thread_key,
        )
    )
    found = result.scalars().first()
    if found is not None:
        reopen_if_she_wrote(found, messages)
    if found is not None and found.match_status == "closed":
        raise HTTPException(status_code=409, detail="This match is closed.")
    if found is not None and found.handled_by != "closed":
        if found.agent_name != agent:
            raise HTTPException(status_code=409, detail="This thread belongs to another agent.")
        return found
    if found is not None:
        found.thread_key = None
    created = await create_conversation(
        session, customer_id=customer_id, agent_name=agent, user_id=user_id, trigger="chat", title=thread_key[:200]
    )
    created.thread_key = thread_key
    await session.commit()
    return created


async def _card_saved_at(session: AsyncSession, customer_id: str, user_id: str, thread_key: str) -> datetime | None:
    result = await session.execute(
        select(func.max(MemoryNote.created_at)).where(
            MemoryNote.customer_id == customer_id,
            MemoryNote.agent_name == AGENT,
            or_(MemoryNote.user_id == user_id, MemoryNote.user_id.is_(None)),
            func.lower(MemoryNote.key) == func.lower(f"Match {thread_key}".strip()[:200]),
        )
    )
    return result.scalar()


@router.post("/assist")
async def assist(
    body: AssistIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_api_key: str | None = Header(default=None),
) -> dict:
    key = await find_key(session, x_api_key) if x_api_key else None
    user = await session.get(User, key.user_id) if key else None
    if key is None or user is None or not user.active or (user.role != PLATFORM_ROLE and user.customer_id != key.customer_id):
        raise HTTPException(status_code=401, detail="Invalid API key.")
    customer_id, user_id = key.customer_id, key.user_id
    enabled = await customer_agent_names(session, customer_id) or []
    agent = request.app.state.agents.get(body.agent)
    if agent is None or not _allowed_agent(user, body.agent, enabled):
        raise HTTPException(status_code=403, detail="This agent is not enabled for you.")
    documents = _image(body.image_png_base64) if body.image_png_base64 else []
    conversation = await _thread(session, customer_id, user_id, body.agent, body.thread_key, body.messages)
    await session.commit()
    title = thread_title(body.thread_key, body.her_name) if body.agent == AGENT else None
    if title and conversation.title == body.thread_key[:200]:
        conversation.title = title
        await session.commit()
    message = body.request.strip() or "Suggest a reply"
    if (body.text or "").strip():
        text = body.text.strip()
        message = f"{message}\n\n{strip_contacts(text) if body.agent == AGENT else text}"
    record = conversation.match_thread or []
    if body.agent == AGENT:
        if body.messages is not None:
            record = stamp(merge(record, without_contacts([m.model_dump() for m in body.messages])))
            if record != (conversation.match_thread or []):
                conversation.match_thread = record
                await session.commit()
        if not body.profile and (record or body.messages is not None):
            message = f"{message}\n\n{briefing(record)}"
    bumble = body.agent == AGENT and (body.platform or "").strip().lower() == "bumble"
    state = (body.bumble_state or "").strip().upper() if bumble and not body.profile else ""
    refused = _no_draft_reason(state, record) if state else None
    if refused:
        return {"conversation_id": conversation.id, "reply": "", "thread_messages": len(record),
                "status": f"No draft: {refused}."}
    # One line of text with no chat record is her message, pasted: that is a reply, not an opener.
    said = (body.text or "").strip()
    her_message = bool(said) and "\n" not in said and not has_profile_facts(said, body.her_name)
    opener = (not record and not body.messages and state in ("", "CAN_OPEN") and not her_message
              and not (body.opening_move_question or "").strip())
    if body.agent == AGENT and opener and not body.profile and not documents:
        # A card or profile with only a name, an age and an empty bio is no profile: nothing to build an opener on.
        card = await _card_text(session, customer_id, user_id, body.thread_key)
        if not has_profile_facts(card, body.her_name) and not has_profile_facts(body.text or "", body.her_name):
            return {"conversation_id": conversation.id, "reply": NEED_PROFILE, "thread_messages": 0,
                    "status": "Need her profile: open it fully so the app can sync it."}
    if state in BUMBLE_STATES:
        question = strip_contacts((body.opening_move_question or "").strip())
        message = f"{message}\n\n{_bumble_context(state, question)}"
    host = body.thread_key.split("://", 1)[-1].split("/", 1)[0]
    message = f"Platform: {host}\n{message}"
    if body.agent == AGENT:
        message = f"{message}\n\nThread: {body.thread_key}"
    queue = body.create_draft and body.agent == AGENT
    first = queue and not await list_messages(session, conversation.id)
    saved_before = await _card_saved_at(session, customer_id, user_id, body.thread_key) if body.profile else None
    required = body.mode if body.agent == AGENT else None
    previous = await _last_mode(session, conversation.id) if body.agent == AGENT else None
    result, mode, reason, reply = await _write(request, session, agent, customer_id, user_id, conversation.id, message, documents, required, previous,
                                                       thread_key=body.thread_key, profile=body.text or "",
                                                       question=(body.opening_move_question or ""))
    await session.refresh(conversation)
    if conversation.match_status == "closed":
        # Closed while the coach was writing: drop the reply and any card it saved.
        await delete_card(session, customer_id, user_id, body.thread_key)
        await session.commit()
        raise HTTPException(status_code=409, detail="This match is closed.")
    if body.agent == AGENT and result.status != "completed":
        # A failure text is never handed out as a message to send.
        code = 429 if result.status == "limit_reached" else 502
        raise HTTPException(status_code=code, detail=reply.strip() or "The coach could not write a reply.")
    answer = {"conversation_id": result.conversation_id, "reply": reply, "thread_messages": len(record)}
    if mode:
        answer.update(mode=mode, mode_reason=reason)
    if body.profile:
        saved = await _card_saved_at(session, customer_id, user_id, body.thread_key)
        answer["card_saved"] = saved is not None and saved != saved_before
    kind = kind_of(reply, first) if queue and result.status == "completed" else None
    if kind:
        draft = Draft(
            company_id=customer_id,
            user_id=user_id,
            conversation_id=result.conversation_id,
            thread_key=body.thread_key,
            platform=host[:200],
            her_name=body.her_name.strip(),
            her_last_messages=strip_contacts(body.text or "" if body.her_last_messages is None else body.her_last_messages),
            draft_text=reply.strip(),
            kind=kind,
            mode=mode,
            mode_reason=reason or None,
        )
        await queue_draft(session, Actor(customer_id, user_id), conversation, draft)
        answer["draft_id"] = draft.id
    return answer
