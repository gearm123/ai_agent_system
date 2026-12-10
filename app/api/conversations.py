"""Conversation list, messages, and rename or close."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels.deliver import shared_with_phone
from app.core.handoff import staff_may_open, staff_member
from app.deps import get_session, identify, require_actor
from app.db.repositories import get_conversation, list_conversations, list_messages
from app.schemas import ConversationOut, ConversationPatch, MessageOut

router = APIRouter(dependencies=[Depends(identify)])


def register_conversation_lists(router: APIRouter, agent_names: list[str]) -> None:
    for name in agent_names:
        router.add_api_route(
            f"/{name}/conversations",
            _list_for(name),
            methods=["GET"],
            response_model=list[ConversationOut],
        )


def _list_for(agent_name: str):
    async def list_for_agent(
        request: Request,
        customer_id: str = Query(min_length=1),
        user_id: str | None = Query(default=None),
        session: AsyncSession = Depends(get_session),
    ) -> list[ConversationOut]:
        actor = require_actor(request.state.actor)
        if customer_id != actor.customer_id:
            raise HTTPException(status_code=403, detail="This key belongs to another company.")
        if agent_name not in request.app.state.agents:
            raise HTTPException(status_code=404, detail="Agent not found.")
        rows = await list_conversations(
            session,
            customer_id=actor.customer_id,
            agent_name=agent_name,
            user_id=user_id,
        )
        return [ConversationOut.model_validate(row, from_attributes=True) for row in rows]

    return list_for_agent


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageOut])
async def get_messages(
    conversation_id: str,
    request: Request,
    include_internal: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
) -> list[MessageOut]:
    actor = require_actor(request.state.actor)
    conversation = await _readable(session, actor, conversation_id)
    rows = await list_messages(session, conversation.id)
    if not include_internal:
        rows = [
            row
            for row in rows
            if (row.role == "staff" and row.type == "text")
            or (row.role in {"user", "model"} and row.type in {"text", "event"} and not (row.content or {}).get("internal"))
        ]
    return [MessageOut.model_validate(row, from_attributes=True) for row in rows]


@router.patch("/conversations/{conversation_id}", response_model=ConversationOut)
async def patch_conversation(
    conversation_id: str,
    body: ConversationPatch,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ConversationOut:
    actor = require_actor(request.state.actor)
    conversation = await _readable(session, actor, conversation_id)
    if body.title is not None:
        conversation.title = body.title[:200]
    if body.status is not None:
        if body.status not in {"open", "closed"}:
            raise HTTPException(status_code=400, detail="Status must be open or closed.")
        conversation.status = body.status
    await session.commit()
    await session.refresh(conversation)
    return ConversationOut.model_validate(conversation, from_attributes=True)


async def _readable(session, actor, conversation_id: str):
    conversation = await get_conversation(session, conversation_id)
    if conversation is None or conversation.customer_id != actor.customer_id:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    if getattr(actor, "platform_admin", False) or conversation.user_id == actor.user_id:
        return conversation
    if await staff_member(session, actor.customer_id, actor.user_id) is not None:
        # On a number shared with the owner's phone, the team follows every chat.
        if staff_may_open(conversation) or (
            conversation.channel == "whatsapp" and await shared_with_phone(session, actor.customer_id)
        ):
            return conversation
    raise HTTPException(status_code=404, detail="Conversation not found.")
