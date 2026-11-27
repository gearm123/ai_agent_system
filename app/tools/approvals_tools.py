"""A generic approval request for actions that are not a registered side-effect tool."""

from __future__ import annotations

from app.core.approvals import queue_approval
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="request_approval",
        description="Ask a human to approve a custom action. Does not perform the action. Use this when no specific tool exists for the change.",
        parameters={
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "What the human should approve, in one or two sentences."},
                "action": {"type": "string", "description": "Short action name, for example mark_invoice_matched."},
                "payload": {"type": "object", "description": "Data the approver needs."},
            },
            "required": ["summary", "action", "payload"],
        },
        implementation=request_approval,
    ))


async def request_approval(ctx: ToolContext, summary: str, action: str, payload: dict) -> dict:
    approval = await queue_approval(
        ctx.session,
        customer_id=ctx.customer_id,
        agent_name=ctx.agent_name,
        conversation_id=ctx.conversation_id,
        parent_conversation_id=ctx.parent_conversation_id,
        run_id=ctx.run_id,
        action=action,
        args=payload,
        summary=summary,
        context=ctx.context,
        user_id=ctx.user_id,
    )
    return {"status": "pending_approval", "approval_id": approval.id, "summary": approval.summary}
