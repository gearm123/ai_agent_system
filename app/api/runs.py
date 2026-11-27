"""Run inspection."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun
from app.db.repositories import list_run_messages
from app.deps import get_session, identify, require_actor
from app.schemas import ChildRunOut, RunOut, StepOut

router = APIRouter(prefix="/runs", dependencies=[Depends(identify)])


@router.get("/{run_id}", response_model=RunOut)
async def get_run(run_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> RunOut:
    actor = require_actor(request.state.actor)
    run = await session.get(AgentRun, run_id)
    if run is None or run.customer_id != actor.customer_id:
        raise HTTPException(status_code=404, detail="Run not found.")
    messages = await list_run_messages(session, run_id)
    calls = [message for message in messages if message.type == "function_call"]
    responses = {
        (message.content or {}).get("id"): message
        for message in messages
        if message.type == "function_response"
    }
    step_log = []
    for call in calls:
        content = call.content or {}
        response = responses.get(content.get("id"))
        result = ""
        if response is not None:
            result = str((response.content or {}).get("result"))
        step_log.append(StepOut(name=str(content.get("name") or ""), args=content.get("args") or {}, result=result[:500]))
    children = list(
        (
            await session.execute(
                select(AgentRun).where(AgentRun.parent_run_id == run.id).order_by(AgentRun.started_at.asc())
            )
        ).scalars()
    )
    return RunOut(
        id=run.id,
        agent_name=run.agent_name,
        conversation_id=run.conversation_id,
        parent_run_id=run.parent_run_id,
        trigger=run.trigger,
        status=run.status,
        steps=run.steps,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        error=run.error,
        started_at=run.started_at,
        finished_at=run.finished_at,
        step_log=step_log,
        children=[
            ChildRunOut(
                id=child.id,
                agent_name=child.agent_name,
                status=child.status,
                steps=child.steps,
                input_tokens=child.input_tokens,
                output_tokens=child.output_tokens,
                error=child.error,
            )
            for child in children
        ],
    )
