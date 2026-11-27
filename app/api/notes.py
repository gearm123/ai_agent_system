"""Admin editing of memory notes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.repositories import create_note, customer_agent_names, deactivate_note, list_notes, update_note
from app.deps import get_session, identify, require_actor
from app.schemas import NoteIn, NoteOut, NoteUpdate

router = APIRouter(dependencies=[Depends(identify)])


def register_note_routes(router: APIRouter, agent_names: list[str]) -> None:
    for name in agent_names:
        router.add_api_route(f"/{name}/notes", _list(name), methods=["GET"], response_model=list[NoteOut])
        router.add_api_route(f"/{name}/notes", _create(name), methods=["POST"], response_model=NoteOut)
        router.add_api_route(f"/{name}/notes/{{note_id}}", _correct(name), methods=["PATCH"], response_model=NoteOut)


def _list(agent_name: str):
    async def list_agent_notes(
        request: Request,
        customer_id: str = Query(min_length=1),
        user_id: str | None = Query(default=None),
        session: AsyncSession = Depends(get_session),
    ) -> list[NoteOut]:
        actor = await _require_agent(request, session, customer_id, agent_name)
        rows = await list_notes(session, customer_id=actor.customer_id, agent_name=agent_name, user_id=user_id)
        return [NoteOut.model_validate(row, from_attributes=True) for row in rows]

    return list_agent_notes


def _create(agent_name: str):
    async def create_agent_note(
        body: NoteIn,
        request: Request,
        session: AsyncSession = Depends(get_session),
    ) -> NoteOut:
        actor = await _require_agent(request, session, body.customer_id, agent_name)
        if body.user_id and body.user_id != actor.user_id:
            raise HTTPException(status_code=403, detail="This key belongs to another user.")
        note = await create_note(
            session,
            customer_id=actor.customer_id,
            agent_name=agent_name,
            user_id=actor.user_id,
            content=body.content,
            source="admin",
            created_by=body.created_by or "admin",
        )
        return NoteOut.model_validate(note, from_attributes=True)

    return create_agent_note


def _correct(agent_name: str):
    async def correct_agent_note(
        note_id: str,
        body: NoteUpdate,
        request: Request,
        session: AsyncSession = Depends(get_session),
    ) -> NoteOut:
        actor = await _require_agent(request, session, body.customer_id, agent_name)
        note = await update_note(
            session,
            note_id,
            customer_id=actor.customer_id,
            agent_name=agent_name,
            content=body.content,
        )
        if note is None:
            raise HTTPException(status_code=404, detail="Note not found.")
        return NoteOut.model_validate(note, from_attributes=True)

    return correct_agent_note


@router.delete("/notes/{note_id}", status_code=204)
async def delete_note(
    note_id: str,
    request: Request,
    customer_id: str = Query(min_length=1),
    session: AsyncSession = Depends(get_session),
) -> None:
    actor = require_actor(request.state.actor)
    if customer_id != actor.customer_id:
        raise HTTPException(status_code=403, detail="This key belongs to another company.")
    note = await deactivate_note(session, note_id, customer_id=actor.customer_id)
    if note is None:
        raise HTTPException(status_code=404, detail="Note not found.")


async def _require_agent(request: Request, session: AsyncSession, customer_id: str, agent_name: str):
    actor = require_actor(request.state.actor)
    if customer_id != actor.customer_id:
        raise HTTPException(status_code=403, detail="This key belongs to another company.")
    if agent_name not in request.app.state.agents:
        raise HTTPException(status_code=404, detail="Agent not found.")
    enabled = await customer_agent_names(session, customer_id)
    if enabled is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    if agent_name not in enabled:
        raise HTTPException(status_code=404, detail="This customer does not have this agent.")
    return actor
