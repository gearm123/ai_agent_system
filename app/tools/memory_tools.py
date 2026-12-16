"""Long-term notes stored for one agent, optionally for one user."""

from __future__ import annotations

from app.core.context_builder import keywords, load_notes
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.db.models import Conversation
from app.db.repositories import create_note


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="save_note",
        description="Save one clear sentence the agent should remember later. scope=user keeps it for this user. scope=agent shares it for the agent.",
        parameters={
            "type": "object",
            "properties": {
                "note": {"type": "string", "description": "One factual sentence."},
                "scope": {"type": "string", "description": "agent or user.", "enum": ["agent", "user"]},
                "key": {"type": "string", "description": "Optional name for this note. Saving the same key again replaces the note."},
            },
            "required": ["note"],
        },
        implementation=save_note,
    ))
    registry.register(ToolSpec(
        name="search_notes",
        description="Find memory notes for this agent that match a query.",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Words to look for."}},
            "required": ["query"],
        },
        implementation=search_notes,
    ))


async def save_note(ctx: ToolContext, note: str, scope: str = "agent", key: str | None = None) -> dict:
    user_id = ctx.user_id if scope == "user" else None
    if scope == "user" and not user_id:
        return {"error": "A user id is required to save a user-scoped note."}
    saved = await create_note(
        ctx.session,
        customer_id=ctx.customer_id,
        agent_name=ctx.agent_name,
        user_id=user_id,
        content=note,
        source="agent",
        created_by=ctx.agent_name,
        key=key,
    )
    return {"id": saved.id, "status": "saved"}


async def search_notes(ctx: ToolContext, query: str) -> dict:
    conversation = await ctx.session.get(Conversation, ctx.conversation_id) if ctx.conversation_id else None
    notes = await load_notes(
        ctx.session,
        customer_id=ctx.customer_id,
        agent_name=ctx.agent_name,
        user_id=ctx.user_id,
        message=query,
        limit=ctx.settings.memory_note_limit,
        thread_key=conversation.thread_key if conversation else None,
    )
    terms = set(keywords(query))
    matched = []
    for note in notes:
        haystack = note.content.lower()
        if not terms or any(term in haystack for term in terms):
            matched.append({"id": note.id, "content": note.content, "created_at": note.created_at.isoformat()})
    return {"notes": matched[:20]}
