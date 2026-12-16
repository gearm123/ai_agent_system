"""What the /dating app reads that the staff app had no page for. Only for the dating company's own users."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.drafts import AGENT, uses_drafts
from app.api.staff_app import _ready
from app.db.models import CustomerConfig, MemoryNote
from app.deps import Actor, get_session, identify
from app.staff.access import PLATFORM_ROLE

router = APIRouter(prefix="/staff/dating", dependencies=[Depends(identify)])


async def _member(request: Request, session: AsyncSession) -> Actor:
    """The company's own users, and platform admins."""
    actor, user = await _ready(request, session, "chat")
    company = request.app.state.settings.dating_company_id
    if actor.customer_id != company or (user.customer_id != company and user.role != PLATFORM_ROLE) or not await uses_drafts(session, user, company):
        raise HTTPException(status_code=403, detail="The dating coach is not available for this account.")
    return actor


@router.get("")
async def overview(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """The playbook, the Style notes and the match cards."""
    actor = await _member(request, session)
    config = await session.get(CustomerConfig, actor.customer_id)
    result = await session.execute(
        select(MemoryNote)
        .where(
            MemoryNote.customer_id == actor.customer_id,
            MemoryNote.agent_name == AGENT,
            MemoryNote.active.is_(True),
            or_(MemoryNote.user_id == actor.user_id, MemoryNote.user_id.is_(None)),
        )
        .order_by(MemoryNote.created_at.desc())
    )
    style, cards = [], []
    for note in result.scalars():
        key = note.key or ""
        if key.lower().startswith("style:") or note.content.lower().startswith("style:"):
            style.append({"id": note.id, "content": note.content})
        elif key.lower().startswith("match "):
            cards.append({"id": note.id, "thread_key": key[6:], "content": note.content})
    return {"playbook": (config.dating_playbook if config else "") or "", "style": style, "cards": cards}
