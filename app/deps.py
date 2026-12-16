"""Shared FastAPI dependencies."""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies.keys import find_key
from app.db.models import User
from app.staff.access import PLATFORM_ROLE, accounts_for_login, user_email
from app.staff.sessions import SESSION_COOKIE, SESSION_HEADER, session_from_token


DATING_APP_HEADER = "x-dating-app"  # sent by the staff app when it runs at /dating


@dataclass
class Actor:
    customer_id: str
    user_id: str
    admin: bool = False
    platform_admin: bool = False
    via: str = "key"


async def get_session(request: Request):
    factory = request.app.state.session_factory
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def allow_personal_key(endpoint):
    """Mark an endpoint that uses ``identify`` as open to personal access keys. /assist reads its key itself."""
    endpoint.personal_key_allowed = True
    return endpoint


async def identify(
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_api_key: str | None = Header(default=None),
) -> Actor:
    expected = request.app.state.settings.api_key
    if expected and x_api_key and secrets.compare_digest(x_api_key, expected):
        actor = Actor(customer_id="", user_id="", admin=True, via="key")
        request.state.actor = actor
        request.state.staff_session = None
        return actor
    if x_api_key:
        row = await find_key(session, x_api_key)
        if row is None:
            raise HTTPException(status_code=401, detail="Invalid API key.")
        if row.personal and not getattr(request.scope.get("endpoint"), "personal_key_allowed", False):
            raise HTTPException(status_code=403, detail="A personal access key cannot use this endpoint.")
        actor = Actor(customer_id=row.customer_id, user_id=row.user_id, via="key")
        request.state.actor = actor
        request.state.staff_session = None
        return actor
    raw = request.headers.get(SESSION_HEADER)
    if raw is None:
        raw = request.cookies.get(SESSION_COOKIE)
    staff = await session_from_token(session, raw)
    if staff is None:
        raise HTTPException(status_code=401, detail="Invalid API key.")
    user = await session.get(User, staff.user_id)
    if user is None or not user.active:
        raise HTTPException(status_code=401, detail="Invalid API key.")
    actor = Actor(
        customer_id=staff.customer_id or "",
        user_id=user.id,
        platform_admin=bool(staff.platform_admin),
        via="session",
    )
    if user.role == PLATFORM_ROLE and request.headers.get(DATING_APP_HEADER):
        await _act_in_dating_company(request, session, actor, user)
    request.state.actor = actor
    request.state.staff_session = staff
    return actor


async def _act_in_dating_company(request: Request, session: AsyncSession, actor: Actor, user: User) -> None:
    """A platform admin in /dating works in the dating company, whichever company /app has selected. With an
    account there under the same email they act as it, so their own matches and drafts are what they see.
    Only this request changes; the session does not."""
    actor.customer_id = request.app.state.settings.dating_company_id
    email = user_email(user)
    if not email:
        return
    for other in await accounts_for_login(session, email):
        if other.customer_id == actor.customer_id and other.role != PLATFORM_ROLE:
            actor.user_id, actor.platform_admin = other.id, False
            return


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
