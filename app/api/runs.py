"""Run inspection."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun
from app.db.repositories import list_run_messages
from app.deps import get_session, require_api_key
from app.schemas import RunOut, StepOut

router = APIRouter(prefix="/runs", dependencies=[Depends(require_api_key)])


@router.get("/{run_id}", response_model=RunOut)
async def get_run(run_id: str, session: AsyncSession = Depends(get_session)) -> RunOut:
    run = await session.get(AgentRun, run_id)
    if run is None:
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
    return RunOut(
        id=run.id,
        agent_name=run.agent_name,
        conversation_id=run.conversation_id,
        trigger=run.trigger,
        status=run.status,
        steps=run.steps,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        error=run.error,
        started_at=run.started_at,
        finished_at=run.finished_at,
        step_log=step_log,
    )
