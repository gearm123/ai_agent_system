"""Dating-coach drafts: an automation creates and collects them, their user approves them."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.staff_app import _allowed_agent, _ready
from app.db.models import Conversation, Draft, User
from app.db.repositories import customer_agent_names
from app.deps import Actor, allow_personal_key, get_session, identify, require_actor
from app.staff.access import PLATFORM_ROLE

AGENT = "dating-coach"
# The tagged lines the coach answers with when there is nothing to send.
TAGS = {"🔔 Your move:": "your_move", "⏸ Her move:": "her_move", "✋ Let it go:": "let_go"}
SENDABLE = ("reply", "opener")
Kind = Literal["reply", "opener", "your_move", "her_move", "let_go"]
Status = Literal["pending", "approved", "skipped", "sent", "stale"]

router = APIRouter(prefix="/drafts", dependencies=[Depends(identify)])
staff_router = APIRouter(prefix="/staff/drafts", dependencies=[Depends(identify)])


def kind_of(reply: str, first: bool) -> str | None:
    """The draft kind for a coach reply. None when there is nothing to queue."""
    text = reply.strip()
    if not text or text.startswith("✓ Saved"):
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
        "created_at": row.created_at.isoformat() if row.created_at else "",
        "updated_at": row.updated_at.isoformat() if row.updated_at else "",
    }


async def _rows(session: AsyncSession, actor: Actor, status: str) -> list[dict]:
    result = await session.execute(
        select(Draft)
        .where(Draft.company_id == actor.customer_id, Draft.user_id == actor.user_id, Draft.status == status)
        .order_by(Draft.created_at, Draft.id)
    )
    return [_payload(row) for row in result.scalars()]


async def _move(session: AsyncSession, actor: Actor, draft_id: str, allowed: tuple[str, ...], status: str, text: str | None = None) -> dict:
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
    await session.commit()
    return _payload(row)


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
    row = Draft(
        company_id=actor.customer_id,
        user_id=actor.user_id,
        **{**body.model_dump(), "conversation_id": conversation.id},
    )
    session.add(row)
    await session.commit()
    return _payload(row)


@router.get("")
@allow_personal_key
async def list_drafts(request: Request, status: Status = "approved", session: AsyncSession = Depends(get_session)) -> list[dict]:
    return await _rows(session, await _owner(request, session), status)


@router.post("/{draft_id}/sent")
@allow_personal_key
async def mark_sent(draft_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _move(session, await _owner(request, session), draft_id, ("approved",), "sent")


@router.post("/{draft_id}/stale")
@allow_personal_key
async def mark_stale(draft_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _move(session, await _owner(request, session), draft_id, ("pending", "approved"), "stale")


class ApproveIn(BaseModel):
    draft_text: str = Field(min_length=1, max_length=20_000)


@staff_router.get("")
async def staff_pending(request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    return await _rows(session, await _staff(request, session), "pending")


@staff_router.post("/{draft_id}/approve")
async def staff_approve(draft_id: str, body: ApproveIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    text = body.draft_text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="The message is empty.")
    return await _move(session, await _staff(request, session), draft_id, ("pending",), "approved", text)


@staff_router.post("/{draft_id}/skip")
async def staff_skip(draft_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _move(session, await _staff(request, session), draft_id, ("pending",), "skipped")
