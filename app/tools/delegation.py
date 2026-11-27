"""Run another agent as a sub-task. Depth is limited to two delegations."""

from __future__ import annotations

from app.core.registry import Registry, ToolSpec
from app.db.repositories import customer_agent_names
from app.core.types import ToolContext

MAX_DEPTH = 2


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="delegate_to_agent",
        description="Ask another agent to handle a specialist task and return its final answer. Only agents listed for this agent can be called.",
        parameters={
            "type": "object",
            "properties": {
                "agent_name": {"type": "string", "description": "Target agent name, for example invoice-clerk."},
                "task": {"type": "string", "description": "Self-contained task with the facts the other agent needs."},
            },
            "required": ["agent_name", "task"],
        },
        implementation=delegate_to_agent,
        timeout=120,
    ))


async def delegate_to_agent(ctx: ToolContext, agent_name: str, task: str) -> dict:
    if ctx.delegation_depth >= MAX_DEPTH:
        return {"error": "Delegation depth limit reached."}
    if agent_name not in ctx.permissions.delegate_agents:
        return {"error": f"This agent cannot delegate to '{agent_name}'."}
    target = ctx.agents.get(agent_name)
    if target is None:
        return {"error": f"Agent '{agent_name}' does not exist."}
    enabled = await customer_agent_names(ctx.session, ctx.customer_id)
    if not enabled or agent_name not in enabled:
        return {"error": f"This company does not have the agent '{agent_name}'."}
    from app.core.runner import run_agent

    result = await run_agent(
        session=ctx.session,
        agent=target,
        settings=ctx.settings,
        registry=ctx.registry,
        gemini=ctx.gemini,
        agents=ctx.agents,
        customer_id=ctx.customer_id,
        conversation_id=None,
        user_id=ctx.user_id,
        message=None,
        task=task,
        context=ctx.context,
        trigger="task",
        delegation_depth=ctx.delegation_depth + 1,
    )
    return {
        "agent": agent_name,
        "conversation_id": result.conversation_id,
        "reply": result.reply,
        "status": result.status,
        "pending_approvals": result.pending_approvals,
    }
