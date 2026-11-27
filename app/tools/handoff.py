"""Ask a person to take over the conversation."""

from __future__ import annotations

from app.core.handoff import HANDOFF_REPLY, pass_to_team
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.db.repositories import get_conversation


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="escalate_to_human",
        description=(
            "Use it when the user asks for a person, when you can't find the answer or can't help "
            "after trying, or for complaints, refunds and sensitive issues."
        ),
        parameters={
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "Why a person is needed."},
                "summary": {
                    "type": "string",
                    "description": "What the customer asked and what you already tried.",
                },
            },
            "required": ["reason", "summary"],
        },
        implementation=escalate_to_human,
    ))


async def escalate_to_human(ctx: ToolContext, reason: str, summary: str) -> dict:
    target_id = ctx.parent_conversation_id or ctx.conversation_id
    conversation = await get_conversation(ctx.session, target_id)
    if conversation is None:
        return {"error": "Conversation not found."}
    await pass_to_team(
        ctx.session,
        conversation,
        reason=(reason or "").strip() or "the assistant could not help",
        summary=(summary or "").strip(),
        settings=ctx.settings,
        run_id=ctx.run_id,
    )
    return {"status": "handed_off", "reply": HANDOFF_REPLY}
