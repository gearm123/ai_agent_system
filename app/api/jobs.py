"""Scheduled and event triggers. Render cron calls these with the API key."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.agents import _execute
from app.deps import get_session, require_api_key
from app.schemas import ChatResponse, TaskRequest

router = APIRouter(prefix="/jobs", dependencies=[Depends(require_api_key)])


@router.post("/{agent_name}", response_model=ChatResponse)
async def run_job(
    agent_name: str,
    body: TaskRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ChatResponse:
    if agent_name not in request.app.state.agents:
        raise HTTPException(status_code=404, detail="Agent not found.")
    return await _execute(
        request,
        session,
        agent_name,
        customer_id=body.customer_id,
        conversation_id=None,
        user_id=body.user_id,
        message=None,
        task=body.task,
        context=body.context,
        trigger="task",
    )
