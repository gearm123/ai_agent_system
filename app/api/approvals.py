"""Human approval of side-effect actions."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.approvals import execute_approval, reject_approval
from app.db.models import Approval
from app.db.repositories import list_approvals
from app.deps import get_session, require_api_key
from app.schemas import ApprovalOut, DecisionIn

router = APIRouter(prefix="/approvals", dependencies=[Depends(require_api_key)])


@router.get("", response_model=list[ApprovalOut])
async def get_approvals(
    customer_id: str = Query(min_length=1),
    status: str | None = Query(default="pending"),
    session: AsyncSession = Depends(get_session),
) -> list[ApprovalOut]:
    rows = await list_approvals(session, customer_id=customer_id, status=status)
    return [_out(row) for row in rows]


@router.get("/{approval_id}", response_model=ApprovalOut)
async def get_approval(approval_id: str, session: AsyncSession = Depends(get_session)) -> ApprovalOut:
    row = await session.get(Approval, approval_id)
    if row is None:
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
    if row.status != "pending":
        raise HTTPException(status_code=409, detail=f"Approval is already {row.status}.")
    updated = await execute_approval(
        session,
        row,
        decided_by=body.decided_by,
        registry=request.app.state.registry,
        settings=request.app.state.settings,
        gemini=request.app.state.gemini,
        agents=request.app.state.agents,
    )
    return _out(updated)


@router.post("/{approval_id}/reject", response_model=ApprovalOut)
async def reject(
    approval_id: str,
    body: DecisionIn,
    session: AsyncSession = Depends(get_session),
) -> ApprovalOut:
    row = await session.get(Approval, approval_id)
    if row is None or row.customer_id != body.customer_id:
        raise HTTPException(status_code=404, detail="Approval not found.")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail=f"Approval is already {row.status}.")
    updated = await reject_approval(session, row, decided_by=body.decided_by, reason=body.reason)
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
