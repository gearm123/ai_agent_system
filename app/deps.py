"""Shared FastAPI dependencies."""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies.keys import find_key


@dataclass
class Actor:
    customer_id: str
    user_id: str
    admin: bool = False


async def get_session(request: Request):
    factory = request.app.state.session_factory
    async with factory() as session:
        yield session
        await session.commit()


async def identify(
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_api_key: str | None = Header(default=None),
) -> Actor:
    expected = request.app.state.settings.api_key
    if expected and x_api_key and secrets.compare_digest(x_api_key, expected):
        actor = Actor(customer_id="", user_id="", admin=True)
        request.state.actor = actor
        return actor
    if not x_api_key:
        raise HTTPException(status_code=401, detail="Invalid API key.")
    row = await find_key(session, x_api_key)
    if row is None:
        raise HTTPException(status_code=401, detail="Invalid API key.")
    actor = Actor(customer_id=row.customer_id, user_id=row.user_id, admin=False)
    request.state.actor = actor
    return actor


def require_actor(actor: Actor) -> Actor:
    if actor.admin:
        raise HTTPException(status_code=403, detail="Use a company access key.")
    return actor


def same_company(actor: Actor, customer_id: str) -> None:
    if actor.admin:
        return
    if customer_id != actor.customer_id:
        raise HTTPException(status_code=403, detail="This key belongs to another company.")


async def require_api_key(request: Request, x_api_key: str | None = Header(default=None)) -> None:
    expected = request.app.state.settings.api_key
    if not expected or not x_api_key or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=401, detail="Invalid API key.")
