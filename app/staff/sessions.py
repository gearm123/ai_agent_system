"""Staff browser sessions. The cookie holds the raw id; the database holds its hash."""

from __future__ import annotations

import secrets
from datetime import timedelta

from fastapi import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies.keys import hash_key
from app.db.models import StaffSession, new_id, utcnow

SESSION_COOKIE = "staff_session"
CSRF_COOKIE = "staff_csrf"
SESSION_HEADER = "X-Staff-Session"
SESSION_DAYS = 14


def new_session_token() -> str:
    return "ss_" + secrets.token_urlsafe(32)


def new_csrf_token() -> str:
    return secrets.token_urlsafe(24)


def request_is_https(request) -> bool:
    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    return request.url.scheme == "https" or forwarded == "https"


def set_session_cookies(response: Response, request, raw_token: str, csrf: str) -> None:
    secure = request_is_https(request)
    response.set_cookie(
        SESSION_COOKIE,
        raw_token,
        max_age=SESSION_DAYS * 24 * 3600,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf,
        max_age=SESSION_DAYS * 24 * 3600,
        httponly=False,
        secure=secure,
        samesite="lax",
        path="/",
    )


def clear_session_cookies(response: Response, request) -> None:
    secure = request_is_https(request)
    response.delete_cookie(SESSION_COOKIE, path="/", secure=secure, samesite="lax")
    response.delete_cookie(CSRF_COOKIE, path="/", secure=secure, samesite="lax")


async def open_staff_session(
    session: AsyncSession,
    *,
    user_id: str,
    customer_id: str | None,
    platform_admin: bool,
    page_context: dict | None = None,
    embedded: bool = False,
) -> str:
    raw = new_session_token()
    session.add(
        StaffSession(
            id=new_id(),
            token_hash=hash_key(raw),
            user_id=user_id,
            customer_id=customer_id,
            platform_admin=platform_admin,
            page_context=page_context or None,
            embedded=embedded,
            expires_at=utcnow() + timedelta(days=SESSION_DAYS),
        )
    )
    await session.commit()
    return raw


async def session_from_token(session: AsyncSession, raw: str | None) -> StaffSession | None:
    if not raw:
        return None
    result = await session.execute(select(StaffSession).where(StaffSession.token_hash == hash_key(raw)))
    row = result.scalars().first()
    if row is None or row.revoked_at is not None:
        return None
    expires = row.expires_at
    if expires.tzinfo is None:
        from datetime import timezone

        expires = expires.replace(tzinfo=timezone.utc)
    if expires < utcnow():
        return None
    row.last_seen_at = utcnow()
    return row


async def revoke_token(session: AsyncSession, raw: str | None) -> None:
    row = await session_from_token(session, raw)
    if row is None:
        return
    row.revoked_at = utcnow()
    await session.commit()


async def revoke_user_sessions(session: AsyncSession, user_id: str) -> None:
    result = await session.execute(
        select(StaffSession).where(StaffSession.user_id == user_id, StaffSession.revoked_at.is_(None))
    )
    now = utcnow()
    for row in result.scalars():
        row.revoked_at = now
    await session.commit()
