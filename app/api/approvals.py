"""Human approval of side-effect actions."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.approval_auth import authorize_approval, authorize_reject
from app.core.approvals import approval_conversation_ids, reject_approval, user_conversation_id
from app.db.models import Approval, utcnow
from app.db.repositories import list_approvals
from app.deps import get_session, identify, require_actor
from app.notifications import notify
from app.queue.jobs import DELIVER_MESSAGE, EXECUTE_APPROVAL, enqueue
from app.schemas import ApprovalOut, DecisionIn

router = APIRouter(prefix="/approvals", dependencies=[Depends(identify)])


@router.get("", response_model=list[ApprovalOut])
async def get_approvals(
    request: Request,
    customer_id: str = Query(min_length=1),
    status: str | None = Query(default="pending"),
    session: AsyncSession = Depends(get_session),
) -> list[ApprovalOut]:
    actor = require_actor(request.state.actor)
    if customer_id != actor.customer_id:
        raise HTTPException(status_code=403, detail="This key belongs to another company.")
    rows = await list_approvals(session, customer_id=customer_id, status=status)
    return [_out(row) for row in rows]


@router.get("/{approval_id}", response_model=ApprovalOut)
async def get_approval(
    approval_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ApprovalOut:
    actor = require_actor(request.state.actor)
    row = await session.get(Approval, approval_id)
    if row is None or row.customer_id != actor.customer_id:
        raise HTTPException(status_code=404, detail="Approval not found.")
    return _out(row)


@router.post("/{approval_id}/approve", response_model=ApprovalOut)
async def approve(
    approval_id: str,
    body: DecisionIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ApprovalOut:
    row = await session.get(Approval, approval_id)
    if row is None or row.customer_id != body.customer_id:
        raise HTTPException(status_code=404, detail="Approval not found.")
    actor = require_actor(request.state.actor)
    if row.customer_id != actor.customer_id:
        raise HTTPException(status_code=403, detail="This key belongs to another company.")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail=f"Approval is already {row.status}.")
    await authorize_approval(session, actor, row)
    row.status = "approved"
    row.decided_by = actor.user_id
    row.decided_at = utcnow()
    await enqueue(
        session,
        EXECUTE_APPROVAL,
        {"approval_id": row.id, "decided_by": actor.user_id},
        customer_id=row.customer_id,
        max_attempts=1,
    )
    return _out(row)


@router.post("/{approval_id}/reject", response_model=ApprovalOut)
async def reject(
    approval_id: str,
    body: DecisionIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ApprovalOut:
    row = await session.get(Approval, approval_id)
    if row is None or row.customer_id != body.customer_id:
        raise HTTPException(status_code=404, detail="Approval not found.")
    actor = require_actor(request.state.actor)
    if row.customer_id != actor.customer_id:
        raise HTTPException(status_code=403, detail="This key belongs to another company.")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail=f"Approval is already {row.status}.")
    await authorize_reject(session, actor, row)
    updated = await reject_approval(session, row, decided_by=actor.user_id, reason=body.reason)
    reason = body.reason or ""
    text = f"Rejected: {updated.summary} {reason}".strip()
    for conversation_id in approval_conversation_ids(updated):
        await enqueue(
            session,
            DELIVER_MESSAGE,
            {"conversation_id": conversation_id, "text": text},
            customer_id=updated.customer_id,
            max_attempts=1,
            commit=False,
        )
    user_id = (updated.payload or {}).get("_user_id") or ""
    await notify(
        session,
        user_id,
        "approval_rejected",
        {"summary": updated.summary, "reason": reason, "text": text, "approval_id": updated.id},
        ["in_app"],
        customer_id=updated.customer_id,
        conversation_id=user_conversation_id(updated),
        commit=False,
    )
    await session.commit()
    return _out(updated)


def _out(row: Approval) -> ApprovalOut:
    payload = dict(row.payload or {})
    payload.pop("_context", None)
    payload.pop("_user_id", None)
    return ApprovalOut(
        id=row.id,
        agent_name=row.agent_name,
        conversation_id=row.conversation_id,
        run_id=row.run_id,
        action=row.action,
        payload=payload,
        summary=row.summary,
        status=row.status,
        result=row.result,
        decided_by=row.decided_by,
        created_at=row.created_at,
        decided_at=row.decided_at,
    )
