"""In-app notifications for the signed-in user."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Notification
from app.deps import get_session, identify, require_actor

router = APIRouter(prefix="/notifications", dependencies=[Depends(identify)])


@router.get("")
async def list_notifications(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    actor = require_actor(request.state.actor)
    mine = Notification.customer_id == actor.customer_id
    if actor.platform_admin:  # notices about any company, such as a usage limit
        mine = or_(mine, Notification.template == "usage_notice")
    result = await session.execute(
        select(Notification)
        .where(mine, Notification.user_id == actor.user_id, Notification.channel == "in_app")
        .order_by(Notification.created_at.desc())
        .limit(50)
    )
    return [
        {
            "id": row.id,
            "template": row.template,
            "body": row.body,
            "status": row.status,
            "error": row.error,
            "attempts": row.attempts,
            "conversation_id": row.conversation_id,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in result.scalars().all()
    ]
