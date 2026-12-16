"""The dating coach puts a message in the current match's pending draft, when its user asks."""

from __future__ import annotations

from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.db.models import Conversation
from app.deps import Actor


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="save_draft",
        description="Make a message the draft waiting for approval for this chat's match. Only when the user explicitly asks.",
        parameters={
            "type": "object",
            "properties": {"text": {"type": "string", "description": "The exact message to send her."}},
            "required": ["text"],
        },
        implementation=save_draft,
    ))


async def save_draft(ctx: ToolContext, text: str) -> dict:
    from fastapi import HTTPException

    from app.api.drafts import use_as_draft  # the API modules import the tools

    conversation = await ctx.session.get(Conversation, ctx.conversation_id)
    if conversation is None or conversation.user_id != ctx.user_id:
        return {"error": "This chat is not a match's chat."}
    try:
        row = await use_as_draft(ctx.session, Actor(ctx.customer_id, ctx.user_id), conversation, text)
    except HTTPException as exc:
        return {"error": exc.detail}
    return {"status": "saved", "draft": row.draft_text}
