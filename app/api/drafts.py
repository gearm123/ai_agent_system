"""Dating-coach drafts: an automation creates and collects them, their user approves them."""

from __future__ import annotations

import hashlib
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.staff_app import _allowed_agent, _ready
from app.core.match_thread import rebuild, stamp, strip_contacts, unanswered, without_contacts
from app.db.models import Conversation, Draft, MemoryNote, Message, SkippedChat, User, utcnow
from app.db.repositories import create_conversation, customer_agent_names
from app.deps import Actor, allow_personal_key, get_session, identify, require_actor
from app.staff.access import PLATFORM_ROLE

AGENT = "dating-coach"
# The tagged lines the coach answers with when there is nothing to send.
TAGS = {"🔔 Your move:": "your_move", "⏸ Her move:": "her_move", "✋ Let it go:": "let_go"}
# Lines that only tell the user something. They are never drafts.
NOT_DRAFTS = ("✓ Saved", "📄 Need her profile", "⏸ No reply", "⚠ Coach couldn't")
SENDABLE = ("reply", "opener")
Kind = Literal["reply", "opener", "your_move", "her_move", "let_go"]
# "sending": claimed by the automation. "check": it may or may not have gone out; only the user sends it again.
Status = Literal["pending", "approved", "sending", "check", "skipped", "sent", "stale", "not_sent"]
CloseReason = Literal["escalated", "let_go", "ended_by_user", "unmatched", "no_reply"]
# Dismissing one of these drafts ends the match.
CLOSES = {"your_move": "escalated", "let_go": "let_go"}

Mode = Literal["Genuine", "Playful", "Warm", "Close", "Calm"]
MODES = ("Genuine", "Playful", "Warm", "Close", "Calm")
_MODE_LINE = re.compile(r"^\s*\[mode:\s*(" + "|".join(MODES) + r")\s*(?:[—–:|-]\s*(.*?))?\s*\]\s*", re.I)

PLATFORMS = ("Tinder", "OkCupid", "Bumble")

router = APIRouter(prefix="/drafts", dependencies=[Depends(identify)])
staff_router = APIRouter(prefix="/staff/drafts", dependencies=[Depends(identify)])
match_router = APIRouter(prefix="/matches", dependencies=[Depends(identify)])
skipped_router = APIRouter(prefix="/skipped", dependencies=[Depends(identify)])
staff_skipped_router = APIRouter(prefix="/staff/skipped", dependencies=[Depends(identify)])


def thread_title(thread_key: str, her_name: str) -> str | None:
    """"<her name> · <Platform>". None without a name or on an unknown platform."""
    labels = thread_key.split("://", 1)[-1].split("/", 1)[0].lower().split(".")
    platform = next((name for name in PLATFORMS if name.lower() in labels), None)
    if not platform or not her_name.strip():
        return None
    suffix = f" · {platform}"
    return f"{her_name.strip()[:200 - len(suffix)]}{suffix}"


def split_mode(reply: str) -> tuple[str | None, str, str]:
    """(mode, reason, reply without its mode line). The coach starts each reply with that line."""
    found = _MODE_LINE.match(reply)
    if not found:
        return None, "", reply
    return found.group(1).capitalize(), (found.group(2) or "").strip()[:500], reply[found.end():]


_TAG = re.compile(r"^[ \t]*\[(?!mode\b)[^\]\n]{1,24}\][ \t]*", re.I | re.M)


def strip_tags(text: str) -> str:
    """The reply without bracket tags such as "[genuine]" at the start of a line. A leading mode line is kept."""
    found = _MODE_LINE.match(text)
    head = text[: found.end()] if found else ""
    return head + _TAG.sub("", text[len(head):])


_PUNCTUATION = re.compile(r"(?P<keep>\.{3,}|…|(?<=\d)[.,](?=\d))|(?P<drop>[.,])")


def texting(text: str) -> str:
    """A message as people text it: no commas or periods, except inside numbers and in "...". ? and ! stay."""
    def one(found: re.Match) -> str:
        if found.group("keep"):
            return found.group()
        start, end = found.span()
        before = text[start - 1] if start else " "
        after = text[end] if end < len(text) else " "
        # Between two words the mark becomes a space, so the words do not run together.
        return " " if not before.isspace() and not after.isspace() and after not in "?!" else ""

    cleaned = _PUNCTUATION.sub(one, text)
    return "\n".join(re.sub(r"[ \t]{2,}", " ", line).strip() for line in cleaned.split("\n")).strip()


def kind_of(reply: str, first: bool) -> str | None:
    """The draft kind for a coach reply. None when there is nothing to queue."""
    text = reply.strip()
    if not text or text.startswith(NOT_DRAFTS):
        return None
    for tag, kind in TAGS.items():
        if text.startswith(tag):
            return kind
    return "opener" if first else "reply"


async def uses_drafts(session: AsyncSession, user: User, customer_id: str) -> bool:
    return _allowed_agent(user, AGENT, await customer_agent_names(session, customer_id) or [])


def _payload(row: Draft) -> dict:
    return {
        "id": row.id,
        "conversation_id": row.conversation_id,
        "thread_key": row.thread_key,
        "platform": row.platform,
        "her_name": row.her_name,
        "her_last_messages": row.her_last_messages,
        "draft_text": row.draft_text,
        "kind": row.kind,
        "status": row.status,
        "failure_reason": row.failure_reason or "",
        "approved_text": row.approved_text,
        "approved_hash": row.approved_hash,
        "mode": row.mode or "",
        "mode_reason": row.mode_reason or "",
        "created_at": row.created_at.isoformat() if row.created_at else "",
        "updated_at": row.updated_at.isoformat() if row.updated_at else "",
    }


async def _rows(session: AsyncSession, actor: Actor, *statuses: str) -> list[dict]:
    result = await session.execute(
        select(Draft)
        .where(Draft.company_id == actor.customer_id, Draft.user_id == actor.user_id, Draft.status.in_(statuses))
        .order_by(Draft.created_at, Draft.id)
    )
    return [_payload(row) for row in result.scalars()]


async def _move(session: AsyncSession, actor: Actor, draft_id: str, allowed: tuple[str, ...], status: str, text: str | None = None, reason: str = "") -> dict:
    row = await session.get(Draft, draft_id)
    if row is None or row.company_id != actor.customer_id or row.user_id != actor.user_id:
        raise HTTPException(status_code=404, detail="Draft not found.")
    if row.status not in allowed:
        raise HTTPException(status_code=409, detail=f"This draft is {row.status}.")
    if text is not None:
        if row.kind not in SENDABLE:
            raise HTTPException(status_code=400, detail="There is nothing to send in this draft.")
        row.draft_text = text
    row.status = status
    row.failure_reason = reason
    if status == "approved":
        row.approved_text = row.draft_text
        row.approved_hash = hashlib.sha256(row.draft_text.encode("utf-8")).hexdigest()
    elif status == "pending":
        row.approved_text = row.approved_hash = None
    await session.commit()
    return _payload(row)


async def delete_card(session: AsyncSession, customer_id: str, user_id: str, thread_key: str) -> None:
    """Remove the match's card note. The key is cut to the length notes are saved with."""
    await session.execute(
        delete(MemoryNote).where(
            MemoryNote.customer_id == customer_id,
            MemoryNote.agent_name == AGENT,
            or_(MemoryNote.user_id == user_id, MemoryNote.user_id.is_(None)),
            func.lower(MemoryNote.key) == func.lower(f"Match {thread_key}".strip()[:200]),
        )
    )


async def _match(session: AsyncSession, actor: Actor, thread_key: str) -> Conversation | None:
    result = await session.execute(
        select(Conversation).where(
            Conversation.customer_id == actor.customer_id,
            Conversation.user_id == actor.user_id,
            Conversation.agent_name == AGENT,
            Conversation.thread_key == thread_key,
        )
    )
    return result.scalars().first()


async def _close(session: AsyncSession, actor: Actor, conversation: Conversation, thread_key: str, reason: str) -> dict:
    """End a match. One already closed keeps its first reason and time."""
    if conversation.match_status != "closed":
        conversation.match_status = "closed"
        conversation.close_reason = reason
        conversation.closed_at = utcnow()
    await session.execute(
        update(Draft)
        .where(
            Draft.company_id == actor.customer_id,
            Draft.user_id == actor.user_id,
            or_(Draft.thread_key == thread_key, Draft.conversation_id == conversation.id),
            Draft.status.in_(("pending", "not_sent", "check")),
        )
        .values(status="stale", updated_at=utcnow())
    )
    # A match closed for silence reopens when she writes, so her card stays.
    if conversation.close_reason != "no_reply":
        await delete_card(session, actor.customer_id, actor.user_id, thread_key)
    await session.commit()
    return {"thread_key": thread_key, "status": conversation.match_status, "close_reason": conversation.close_reason}


def reopen_if_she_wrote(conversation: Conversation, messages: list | None) -> None:
    """A match closed for silence is active again once the app shows a message from her at the end."""
    if conversation.match_status == "closed" and conversation.close_reason == "no_reply" and messages and not messages[-1].mine:
        conversation.match_status = "active"
        conversation.close_reason = None
        conversation.closed_at = None


async def _close_for_draft(session: AsyncSession, actor: Actor, draft: dict, reason: str) -> dict:
    conversation = await _match(session, actor, draft["thread_key"]) or await session.get(Conversation, draft["conversation_id"])
    return await _close(session, actor, conversation, conversation.thread_key or draft["thread_key"], reason)


async def use_as_draft(session: AsyncSession, actor: Actor, conversation: Conversation, reply: str) -> Draft:
    """Make this text the thread's draft waiting for approval. A pending one is replaced; an approved or sent
    one is left alone and a new one is added."""
    if conversation.agent_name != AGENT or not conversation.thread_key:
        raise HTTPException(status_code=400, detail="This chat is not a match's chat.")
    if conversation.match_status == "closed":
        raise HTTPException(status_code=409, detail="This match is closed.")
    mode, reason, text = split_mode(reply)
    text = texting(strip_tags(text))
    if kind_of(text, False) != "reply":
        raise HTTPException(status_code=400, detail="This is not a message to send.")
    mine = (Draft.company_id == actor.customer_id, Draft.user_id == actor.user_id, Draft.thread_key == conversation.thread_key)
    newest = (Draft.created_at.desc(), Draft.id.desc())
    row = (await session.execute(
        select(Draft).where(*mine, Draft.status == "pending", Draft.kind.in_(SENDABLE)).order_by(*newest).limit(1)
    )).scalars().first()
    if row is None:
        name = await session.scalar(select(Draft.her_name).where(*mine, Draft.her_name != "").order_by(*newest).limit(1))
        title = conversation.title or ""
        row = Draft(
            company_id=actor.customer_id,
            user_id=actor.user_id,
            thread_key=conversation.thread_key,
            platform=conversation.thread_key.split("://", 1)[-1].split("/", 1)[0][:200],
            her_name=name or (title.rsplit(" · ", 1)[0] if " · " in title else ""),
            kind="reply" if conversation.match_thread else "opener",
        )
        session.add(row)
    row.conversation_id, row.draft_text = conversation.id, text
    row.mode, row.mode_reason = mode, reason or None
    await session.commit()
    return row


class UseIn(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=36)
    message_id: str = Field(min_length=1, max_length=36)


@staff_router.post("/use")
async def staff_use(body: UseIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """"Use as draft" under one of the coach's messages in a match's chat."""
    actor = await _staff(request, session)
    conversation = await session.get(Conversation, body.conversation_id)
    if conversation is None or conversation.customer_id != actor.customer_id or conversation.user_id != actor.user_id:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    message = await session.get(Message, body.message_id)
    if message is None or message.conversation_id != conversation.id or message.role != "model" or message.type != "text":
        raise HTTPException(status_code=404, detail="Message not found.")
    return _payload(await use_as_draft(session, actor, conversation, str((message.content or {}).get("text") or "")))


async def queue_draft(session: AsyncSession, actor: Actor, conversation: Conversation, row: Draft) -> None:
    """Add a draft to the queue. A "your move" card means she shared a contact outside the app, so the
    match closes as escalated at once; the card itself waits until the user dismisses it."""
    if row.kind == "your_move":
        await _close(session, actor, conversation, conversation.thread_key or row.thread_key, "escalated")
    session.add(row)
    await session.commit()


async def _owner(request: Request, session: AsyncSession) -> Actor:
    """The user behind a key, who must still be active and allowed to use the coach."""
    actor = require_actor(request.state.actor)
    user = await session.get(User, actor.user_id) if actor.user_id else None
    if user is None or not user.active or (user.role != PLATFORM_ROLE and user.customer_id != actor.customer_id):
        raise HTTPException(status_code=401, detail="Invalid API key.")
    if not await uses_drafts(session, user, actor.customer_id):
        raise HTTPException(status_code=403, detail="This agent is not enabled for you.")
    return actor


async def _staff(request: Request, session: AsyncSession) -> Actor:
    actor, user = await _ready(request, session, "chat")
    if not await uses_drafts(session, user, actor.customer_id):
        raise HTTPException(status_code=403, detail="This agent is not enabled for you.")
    return actor


class DraftIn(BaseModel):
    thread_key: str = Field(min_length=1, max_length=500)
    conversation_id: str | None = Field(default=None, max_length=36)
    platform: str = Field(default="", max_length=200)
    her_name: str = Field(default="", max_length=200)
    her_last_messages: str = Field(default="", max_length=20_000)
    draft_text: str = Field(min_length=1, max_length=20_000)
    kind: Kind = "reply"


@router.post("")
@allow_personal_key
async def create_draft(body: DraftIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    actor = await _owner(request, session)
    query = select(Conversation).where(
        Conversation.customer_id == actor.customer_id,
        Conversation.user_id == actor.user_id,
        Conversation.agent_name == AGENT,
    )
    if body.conversation_id:
        query = query.where(Conversation.id == body.conversation_id)
    else:
        query = query.where(Conversation.thread_key == body.thread_key)
    conversation = (await session.execute(query)).scalars().first()
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    match = await _match(session, actor, body.thread_key)
    if "closed" in (conversation.match_status, match.match_status if match else ""):
        raise HTTPException(status_code=409, detail="This match is closed.")
    row = Draft(
        company_id=actor.customer_id,
        user_id=actor.user_id,
        **{**body.model_dump(), "conversation_id": conversation.id},
    )
    await queue_draft(session, actor, match or conversation, row)
    return _payload(row)


@router.get("")
@allow_personal_key
async def list_drafts(request: Request, status: Status = "approved", session: AsyncSession = Depends(get_session)) -> list[dict]:
    return await _rows(session, await _owner(request, session), status)


@router.post("/{draft_id}/claim")
@allow_personal_key
async def claim(draft_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """Take an approved draft for sending. One conditional update, so only one caller can get it."""
    actor = await _owner(request, session)
    taken = await session.execute(
        update(Draft)
        .where(Draft.id == draft_id, Draft.company_id == actor.customer_id, Draft.user_id == actor.user_id, Draft.status == "approved")
        .values(status="sending", updated_at=utcnow())
    )
    await session.commit()
    row = await session.get(Draft, draft_id, populate_existing=True)
    if row is None or row.company_id != actor.customer_id or row.user_id != actor.user_id:
        raise HTTPException(status_code=404, detail="Draft not found.")
    if taken.rowcount != 1:
        raise HTTPException(status_code=409, detail=f"This draft is {row.status}.")
    return _payload(row)


@router.post("/{draft_id}/sent")
@allow_personal_key
async def mark_sent(draft_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _move(session, await _owner(request, session), draft_id, ("approved", "sending"), "sent")


@router.post("/{draft_id}/stale")
@allow_personal_key
async def mark_stale(draft_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _move(session, await _owner(request, session), draft_id, ("pending", "approved", "sending"), "stale")


class NotSentIn(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


@router.post("/{draft_id}/not_sent")
@allow_personal_key
async def mark_not_sent(draft_id: str, body: NotSentIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """The automation tried to send an approved draft and gave up."""
    return await _move(session, await _owner(request, session), draft_id, ("approved", "sending"), "not_sent", reason=body.reason)


@router.post("/{draft_id}/check")
@allow_personal_key
async def mark_check(draft_id: str, body: NotSentIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """The automation cannot tell whether the draft went out."""
    return await _move(session, await _owner(request, session), draft_id, ("sending",), "check", reason=body.reason)


class ApproveIn(BaseModel):
    draft_text: str = Field(min_length=1, max_length=20_000)


@staff_router.get("")
async def staff_pending(request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    return await _rows(session, await _staff(request, session), "pending", "approved", "sending", "not_sent", "check")


@staff_router.post("/{draft_id}/approve")
async def staff_approve(draft_id: str, body: ApproveIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    text = body.draft_text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="The message is empty.")
    return await _move(session, await _staff(request, session), draft_id, ("pending",), "approved", text)


@staff_router.post("/{draft_id}/edit")
async def staff_edit(draft_id: str, body: ApproveIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """Change the text. An approved draft goes back to pending and must be approved again. One being sent cannot change."""
    text = body.draft_text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="The message is empty.")
    return await _move(session, await _staff(request, session), draft_id, ("pending", "approved", "not_sent", "check"), "pending", text)


@staff_router.post("/{draft_id}/retry")
async def staff_retry(draft_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """Approve again a draft that could not be sent, or one the user checked and wants sent."""
    return await _move(session, await _staff(request, session), draft_id, ("not_sent", "check"), "approved")


@staff_router.post("/{draft_id}/skip")
async def staff_skip(draft_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    actor = await _staff(request, session)
    draft = await _move(session, actor, draft_id, ("pending", "check"), "skipped")
    if draft["kind"] in CLOSES:
        await _close_for_draft(session, actor, draft, CLOSES[draft["kind"]])
    return draft


@staff_router.post("/{draft_id}/end")
async def staff_end(draft_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """End the conversation with the match this draft belongs to."""
    actor = await _staff(request, session)
    row = await session.get(Draft, draft_id)
    if row is None or row.company_id != actor.customer_id or row.user_id != actor.user_id:
        raise HTTPException(status_code=404, detail="Draft not found.")
    return await _close_for_draft(session, actor, _payload(row), "ended_by_user")


@match_router.get("")
@allow_personal_key
async def list_matches(request: Request, platform: str = "", session: AsyncSession = Depends(get_session)) -> list[dict]:
    actor = await _owner(request, session)
    conversations = await session.execute(
        select(Conversation)
        .where(
            Conversation.customer_id == actor.customer_id,
            Conversation.user_id == actor.user_id,
            Conversation.agent_name == AGENT,
            Conversation.thread_key.is_not(None),
        )
        .order_by(Conversation.created_at, Conversation.id)
    )
    named = await session.execute(
        select(Draft.thread_key, Draft.her_name)
        .where(Draft.company_id == actor.customer_id, Draft.user_id == actor.user_id, Draft.her_name != "")
        .order_by(Draft.created_at, Draft.id)
    )
    names = dict(named.all())
    wanted = platform.strip().lower()
    rows = []
    days = request.app.state.settings.dating_no_reply_days
    for row in conversations.scalars().all():
        # "tinder" and "tinder.com" both name the host of tinder.com/chat/1.
        host = row.thread_key.split("://", 1)[-1].split("/", 1)[0].lower()
        if wanted and wanted != host and wanted not in host.split("."):
            continue
        if row.match_status != "closed" and unanswered(row.match_thread or [], days):
            await _close(session, actor, row, row.thread_key, "no_reply")
        item = {"thread_key": row.thread_key, "her_name": names.get(row.thread_key, ""), "status": row.match_status}
        if row.match_status == "closed":
            item["close_reason"] = row.close_reason
        rows.append(item)
    return rows


class CloseIn(BaseModel):
    reason: CloseReason
    her_name: str = Field(default="", max_length=200)


async def _new_match(session: AsyncSession, actor: Actor, thread_key: str, her_name: str) -> Conversation:
    if len(thread_key) > 500:
        raise HTTPException(status_code=400, detail="The thread key is too long.")
    conversation = await create_conversation(
        session, customer_id=actor.customer_id, agent_name=AGENT, user_id=actor.user_id, trigger="chat",
        title=thread_title(thread_key, her_name) or thread_key[:200],
    )
    conversation.thread_key = thread_key
    return conversation


class ThreadMessage(BaseModel):
    mine: bool
    text: str = Field(min_length=1, max_length=5000)


class ThreadIn(BaseModel):
    messages: list[ThreadMessage] = Field(min_length=1, max_length=1000)
    her_name: str = Field(default="", max_length=200)


@match_router.post("/{thread_key:path}/thread")
@allow_personal_key
async def replace_thread(thread_key: str, body: ThreadIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """Rebuild the match's conversation record from what the app shows now."""
    actor = await _owner(request, session)
    conversation = await _match(session, actor, thread_key)
    if conversation is None:
        conversation = await _new_match(session, actor, thread_key, body.her_name)
    else:
        reopen_if_she_wrote(conversation, body.messages)
        if conversation.match_status == "closed":
            raise HTTPException(status_code=409, detail="This match is closed.")
    conversation.match_thread = rebuild(conversation.match_thread or [], without_contacts([message.model_dump() for message in body.messages]))
    await session.commit()
    return {"thread_messages": len(conversation.match_thread)}


class SentIn(BaseModel):
    text: str = Field(min_length=1, max_length=5000)


@match_router.post("/{thread_key:path}/sent")
@allow_personal_key
async def record_sent(thread_key: str, body: SentIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """The message the user sent, as sent, added to the match's conversation record."""
    actor = await _owner(request, session)
    conversation = await _match(session, actor, thread_key)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Match not found.")
    conversation.match_thread = [*(conversation.match_thread or []), *stamp([{"mine": True, "text": strip_contacts(body.text)}])]
    await session.commit()
    return {"thread_messages": len(conversation.match_thread)}


@match_router.post("/{thread_key:path}/reopen")
@allow_personal_key
async def reopen_match(thread_key: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """Make a closed match active again, on the user's word."""
    actor = await _owner(request, session)
    conversation = await _match(session, actor, thread_key)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Match not found.")
    if conversation.match_status == "closed":
        conversation.match_status = "active"
        conversation.close_reason = None
        conversation.closed_at = None
        # The wait for her answer starts again, or silence would close it at once.
        record = conversation.match_thread or []
        if record:
            conversation.match_thread = [*record[:-1], *stamp([{**record[-1], "at": None}])]
        await session.commit()
    return {"thread_key": thread_key, "status": conversation.match_status}


@match_router.post("/{thread_key:path}/close")
@allow_personal_key
async def close_match(thread_key: str, body: CloseIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    actor = await _owner(request, session)
    conversation = await _match(session, actor, thread_key)
    if conversation is None:
        if not body.her_name.strip():
            raise HTTPException(status_code=404, detail="Match not found.")
        # Closed by name before anything was saved for it: record it, so that it stays closed.
        conversation = await _new_match(session, actor, thread_key, body.her_name)
    return await _close(session, actor, conversation, thread_key, body.reason)


class SkippedIn(BaseModel):
    thread_key: str = Field(min_length=1, max_length=500)
    her_name: str = Field(default="", max_length=200)
    reason: str = Field(min_length=1, max_length=1000)


class SkippedBatch(BaseModel):
    chats: list[SkippedIn] = Field(max_length=1000)


def _skipped(row: SkippedChat) -> dict:
    return {"id": row.id, "thread_key": row.thread_key, "her_name": row.her_name, "reason": row.reason, "status": row.status}


async def _skipped_rows(session: AsyncSession, actor: Actor, *statuses: str) -> list[SkippedChat]:
    result = await session.execute(
        select(SkippedChat)
        .where(SkippedChat.company_id == actor.customer_id, SkippedChat.user_id == actor.user_id, SkippedChat.status.in_(statuses))
        .order_by(SkippedChat.created_at, SkippedChat.id)
    )
    return list(result.scalars())


async def _own_skipped(session: AsyncSession, actor: Actor, skipped_id: str) -> SkippedChat:
    row = await session.get(SkippedChat, skipped_id)
    if row is None or row.company_id != actor.customer_id or row.user_id != actor.user_id:
        raise HTTPException(status_code=404, detail="Skipped chat not found.")
    return row


async def _recorded(session: AsyncSession, actor: Actor) -> set[str]:
    """The thread keys that have a match record."""
    result = await session.execute(
        select(Conversation.thread_key).where(
            Conversation.customer_id == actor.customer_id,
            Conversation.user_id == actor.user_id,
            Conversation.agent_name == AGENT,
            Conversation.thread_key.is_not(None),
        )
    )
    return set(result.scalars())


@skipped_router.post("")
@allow_personal_key
async def record_skipped(body: SkippedBatch, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """Chats the automation left alone. One already listed takes the new name and reason; its status stays."""
    actor = await _owner(request, session)
    known = {row.thread_key: row for row in await _skipped_rows(session, actor, "skipped", "adopt", "adopted")}
    matched = await _recorded(session, actor)
    for chat in body.chats:
        row = known.get(chat.thread_key)
        if row is None:
            if chat.thread_key in matched:
                continue
            row = SkippedChat(company_id=actor.customer_id, user_id=actor.user_id, thread_key=chat.thread_key, status="skipped")
            session.add(row)
            known[chat.thread_key] = row
        row.her_name, row.reason = chat.her_name.strip(), chat.reason
    await session.commit()
    return {"recorded": len(body.chats)}


@skipped_router.get("")
@allow_personal_key
async def list_to_adopt(request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    """The chats the user asked to adopt, which the automation has not read yet."""
    return [_skipped(row) for row in await _skipped_rows(session, await _owner(request, session), "adopt")]


@skipped_router.post("/{skipped_id}/adopted")
@allow_personal_key
async def mark_adopted(skipped_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    row = await _own_skipped(session, await _owner(request, session), skipped_id)
    if row.status != "adopt":
        raise HTTPException(status_code=409, detail="This chat is not waiting to be adopted.")
    row.status = "adopted"
    await session.commit()
    return _skipped(row)


@staff_skipped_router.get("")
async def staff_skipped(request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    actor = await _staff(request, session)
    matched = await _recorded(session, actor)
    rows = await _skipped_rows(session, actor, "skipped", "adopt")
    return [_skipped(row) for row in rows if row.status == "adopt" or row.thread_key not in matched]


@staff_skipped_router.post("/{skipped_id}/adopt")
async def staff_adopt(skipped_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """Make the chat a match. The automation reads it on its next run."""
    actor = await _staff(request, session)
    row = await _own_skipped(session, actor, skipped_id)
    if await _match(session, actor, row.thread_key) is None:
        await _new_match(session, actor, row.thread_key, row.her_name)
    row.status = "adopt"
    await session.commit()
    return _skipped(row)
