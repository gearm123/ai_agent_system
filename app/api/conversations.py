"""Conversation list, messages, and rename or close."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import get_session, require_api_key
from app.db.repositories import get_conversation, list_conversations, list_messages
from app.schemas import ConversationOut, ConversationPatch, MessageOut

router = APIRouter(dependencies=[Depends(require_api_key)])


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
        if agent_name not in request.app.state.agents:
            raise HTTPException(status_code=404, detail="Agent not found.")
        rows = await list_conversations(
            session,
            customer_id=customer_id,
            agent_name=agent_name,
            user_id=user_id,
        )
        return [ConversationOut.model_validate(row, from_attributes=True) for row in rows]

    return list_for_agent


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageOut])
async def get_messages(
    conversation_id: str,
    include_internal: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
) -> list[MessageOut]:
    conversation = await get_conversation(session, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    rows = await list_messages(session, conversation_id)
    if not include_internal:
        rows = [row for row in rows if row.type == "text" and row.role in {"user", "model"}]
    return [MessageOut.model_validate(row, from_attributes=True) for row in rows]


@router.patch("/conversations/{conversation_id}", response_model=ConversationOut)
async def patch_conversation(
    conversation_id: str,
    body: ConversationPatch,
    session: AsyncSession = Depends(get_session),
) -> ConversationOut:
    conversation = await get_conversation(session, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    if body.title is not None:
        conversation.title = body.title[:200]
    if body.status is not None:
        if body.status not in {"open", "closed"}:
            raise HTTPException(status_code=400, detail="Status must be open or closed.")
        conversation.status = body.status
    await session.commit()
    await session.refresh(conversation)
    return ConversationOut.model_validate(conversation, from_attributes=True)
