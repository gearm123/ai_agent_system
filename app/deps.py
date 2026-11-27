"""Shared FastAPI dependencies."""

from __future__ import annotations

import secrets

from fastapi import Header, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession


async def require_api_key(request: Request, x_api_key: str | None = Header(default=None)) -> None:
    expected = request.app.state.settings.api_key
    if not expected or not x_api_key or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=401, detail="Invalid API key.")


async def get_session(request: Request):
    factory = request.app.state.session_factory
    async with factory() as session:
        yield session
        await session.commit()
