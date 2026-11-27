"""Per-company cron schedules. The worker runs them."""

from __future__ import annotations

from croniter import croniter
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Customer, CustomerConfig, Schedule, utcnow
from app.deps import get_session, identify, same_company
from app.queue.jobs import SYNC_KNOWLEDGE
from app.queue.schedules import next_cron

router = APIRouter(prefix="/customers", dependencies=[Depends(identify)])


class ScheduleIn(BaseModel):
    agent_name: str | None = None
    job_kind: str | None = None
    cron: str = Field(min_length=1)
    timezone: str | None = None
    task: str | None = None
    enabled: bool = True


@router.get("/{customer_id}/schedules")
async def list_schedules(
    customer_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    same_company(request.state.actor, customer_id)
    if await session.get(Customer, customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    result = await session.execute(select(Schedule).where(Schedule.customer_id == customer_id))
    return [_out(row) for row in result.scalars().all()]


@router.put("/{customer_id}/schedules")
async def put_schedule(
    customer_id: str,
    body: ScheduleIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    same_company(request.state.actor, customer_id)
    if await session.get(Customer, customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    agent_name = (body.agent_name or "").strip() or None
    job_kind = (body.job_kind or "").strip() or None
    if bool(agent_name) == bool(job_kind):
        raise HTTPException(status_code=400, detail="Set either an agent or a job kind.")
    if agent_name and agent_name not in request.app.state.agents:
        raise HTTPException(status_code=404, detail="Agent not found.")
    if job_kind and job_kind != SYNC_KNOWLEDGE:
        raise HTTPException(status_code=400, detail="The job kind must be sync_knowledge.")
    expression = body.cron.strip()
    if not croniter.is_valid(expression):
        raise HTTPException(status_code=400, detail="The cron expression is not valid.")
    config = await session.get(CustomerConfig, customer_id)
    zone = (body.timezone or "").strip() or (config.timezone if config and config.timezone else "") or request.app.state.settings.timezone
    try:
        nxt = next_cron(expression, zone, utcnow())
    except Exception as exc:
        raise HTTPException(status_code=400, detail="The schedule could not be calculated.") from exc
    result = await session.execute(select(Schedule).where(Schedule.customer_id == customer_id))
    row = None
    for candidate in result.scalars().all():
        if agent_name and candidate.agent_name == agent_name:
            row = candidate
        if job_kind and candidate.job_kind == job_kind:
            row = candidate
    if row is None:
        row = Schedule(customer_id=customer_id, agent_name=agent_name, job_kind=job_kind, cron=expression, timezone=zone)
        session.add(row)
    row.agent_name = agent_name
    row.job_kind = job_kind
    row.cron = expression
    row.timezone = zone
    row.task = (body.task or "").strip() or None
    row.enabled = body.enabled
    row.next_run_at = nxt
    await session.commit()
    await session.refresh(row)
    return _out(row)


def _out(row: Schedule) -> dict:
    return {
        "id": row.id,
        "customer_id": row.customer_id,
        "agent_name": row.agent_name,
        "job_kind": row.job_kind,
        "cron": row.cron,
        "timezone": row.timezone,
        "task": row.task,
        "enabled": row.enabled,
        "last_run_at": row.last_run_at.isoformat() if row.last_run_at else None,
        "next_run_at": row.next_run_at.isoformat() if row.next_run_at else None,
    }
