"""Agent list, per-agent chat, and per-agent task runs."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.runner import run_agent
from app.core.types import AgentConfig, RunResult
from app.db.repositories import customer_agent_names
from app.knowledge.access import effective_sources, visible_tools
from app.deps import get_session, identify, require_actor, same_company
from app.schemas import AgentDetail, AgentOut, ChatRequest, ChatResponse, DelegationOut, StepOut, TaskRequest


def build_agent_router(agents: dict[str, AgentConfig]) -> APIRouter:
    router = APIRouter(dependencies=[Depends(identify)])

    @router.get("", response_model=list[AgentOut])
    async def list_agents(
        request: Request,
        customer_id: str | None = Query(default=None),
        session: AsyncSession = Depends(get_session),
    ) -> list[AgentOut]:
        agents = request.app.state.agents
        if customer_id is None:
            return [_summary(agent) for agent in agents.values()]
        if not request.state.actor.platform_admin:
            same_company(request.state.actor, customer_id)
        enabled = await customer_agent_names(session, customer_id)
        if enabled is None:
            raise HTTPException(status_code=404, detail="Customer not found.")
        listed = []
        for name in enabled:
            agent = agents.get(name)
            if agent is None:
                continue
            sources = await effective_sources(session, customer_id=customer_id, user_id=None, agent=agent)
            listed.append(_summary(agent, sources))
        return listed

    for name in agents:
        router.add_api_route(f"/{name}", _detail(name), methods=["GET"], response_model=AgentDetail)
        router.add_api_route(f"/{name}/chat", _chat(name), methods=["POST"], response_model=ChatResponse)
        router.add_api_route(f"/{name}/run", _run(name), methods=["POST"], response_model=ChatResponse)
    return router


def _summary(agent: AgentConfig, sources: list[str] | None = None) -> AgentOut:
    chosen = agent.data_sources if sources is None else sources
    return AgentOut(
        name=agent.name,
        title=agent.title,
        description=agent.description,
        tools=visible_tools(agent, chosen),
        data_sources=chosen,
    )


def _detail(agent_name: str):
    async def get_agent(request: Request) -> AgentDetail:
        agent = _agent(request, agent_name)
        return AgentDetail(
            name=agent.name,
            title=agent.title,
            description=agent.description,
            tools=visible_tools(agent, agent.data_sources),
            data_sources=agent.data_sources,
            model=agent.model,
            max_steps=agent.max_steps,
            memory_enabled=agent.memory_enabled,
        )

    return get_agent


def _chat(agent_name: str):
    async def chat(
        body: ChatRequest,
        request: Request,
        session: AsyncSession = Depends(get_session),
    ) -> ChatResponse:
        return await _execute(
            request,
            session,
            agent_name,
            customer_id=body.customer_id,
            conversation_id=body.conversation_id,
            user_id=body.user_id,
            message=body.message,
            task=None,
            documents=[item.model_dump() for item in body.documents],
            context=body.context,
            trigger="chat",
        )

    return chat


def _run(agent_name: str):
    async def run_task(
        body: TaskRequest,
        request: Request,
        session: AsyncSession = Depends(get_session),
    ) -> ChatResponse:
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

    return run_task


async def _execute(request: Request, session: AsyncSession, agent_name: str, **kwargs) -> ChatResponse:
    actor = require_actor(request.state.actor)
    same_company(actor, kwargs["customer_id"])
    if kwargs.get("user_id") and kwargs["user_id"] != actor.user_id:
        raise HTTPException(status_code=403, detail="This key belongs to another user.")
    kwargs["customer_id"] = actor.customer_id
    kwargs["user_id"] = actor.user_id
    agent = _agent(request, agent_name)
    enabled = await customer_agent_names(session, kwargs["customer_id"])
    if enabled is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    if agent_name not in enabled:
        raise HTTPException(status_code=404, detail="This customer does not have this agent.")
    try:
        result = await run_agent(
            session=session,
            agent=agent,
            settings=request.app.state.settings,
            registry=request.app.state.registry,
            gemini=request.app.state.gemini,
            agents=request.app.state.agents,
            **kwargs,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _response(result)


def _agent(request: Request, name: str) -> AgentConfig:
    agent = request.app.state.agents.get(name)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    return agent


def _response(result: RunResult) -> ChatResponse:
    return ChatResponse(
        conversation_id=result.conversation_id,
        run_id=result.run_id,
        reply=result.reply,
        steps=[StepOut(name=step.name, args=step.args, result=step.result) for step in result.steps],
        pending_approvals=result.pending_approvals,
        status=result.status,
        handled_by=result.handled_by,
        delegations=[
            DelegationOut(
                agent=str(item.get("agent") or ""),
                status=str(item.get("status") or ""),
                run_id=item.get("run_id"),
                approval_ids=list(item.get("approval_ids") or []),
            )
            for item in result.delegations
        ],
    )
