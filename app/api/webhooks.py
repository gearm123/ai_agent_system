"""A company's outbound webhook endpoints. Platform admins only. A signing secret is shown once, on create and rotate."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.webhooks import EVENTS, LOG_SIZE, new_secret, send_test, url_problem
from app.db.models import Customer, WebhookDelivery, WebhookEndpoint, utcnow
from app.deps import get_session, identify
from app.security.crypto import encrypt_text

router = APIRouter(prefix="/webhooks", dependencies=[Depends(identify)])


class EndpointIn(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    enabled: bool = True
    events: list[str] = Field(default_factory=list)


class EndpointPatch(BaseModel):
    url: str | None = Field(default=None, min_length=1, max_length=2000)
    enabled: bool | None = None
    events: list[str] | None = None


def _platform_admin(request: Request) -> None:
    actor = request.state.actor
    if not (actor.admin or getattr(actor, "platform_admin", False)):
        raise HTTPException(status_code=403, detail="Platform admin role is required.")


async def _checked(url: str) -> str:
    url = url.strip()
    problem = await asyncio.to_thread(url_problem, url)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    return url


def _checked_events(events: list[str]) -> list[str]:
    unknown = [name for name in events if name not in EVENTS]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown event: {unknown[0]}.")
    return [name for name in EVENTS if name in events]


async def _public(session: AsyncSession, row: WebhookEndpoint) -> dict:
    """The secret never appears here."""
    log = await session.scalars(
        select(WebhookDelivery)
        .where(WebhookDelivery.endpoint_id == row.id)
        .order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id)
        .limit(LOG_SIZE)
    )
    return {
        "id": row.id,
        "url": row.url,
        "enabled": row.enabled,
        "events": list(row.events or []),
        "deliveries": [
            {
                "id": item.id,
                "event": item.event,
                "status": item.status,
                "status_code": item.status_code,
                "attempts": item.attempts,
                "error": item.error,
                "created_at": item.created_at.isoformat(),
            }
            for item in log
        ],
    }


async def _endpoint(session: AsyncSession, company_id: str, endpoint_id: str) -> WebhookEndpoint:
    row = await session.get(WebhookEndpoint, endpoint_id)
    if row is None or row.company_id != company_id:
        raise HTTPException(status_code=404, detail="Webhook not found.")
    return row


@router.get("/{company_id}")
async def list_endpoints(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    found = await session.scalars(
        select(WebhookEndpoint).where(WebhookEndpoint.company_id == company_id).order_by(WebhookEndpoint.created_at)
    )
    return {"events": list(EVENTS), "endpoints": [await _public(session, row) for row in found]}


@router.post("/{company_id}")
async def add_endpoint(company_id: str, body: EndpointIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    if await session.get(Customer, company_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    secret = new_secret()
    row = WebhookEndpoint(
        company_id=company_id,
        url=await _checked(body.url),
        enabled=body.enabled,
        events=_checked_events(body.events),
        secret_enc=encrypt_text(request.app.state.settings, secret),
    )
    session.add(row)
    await session.commit()
    return {**await _public(session, row), "secret": secret}


@router.patch("/{company_id}/{endpoint_id}")
async def edit_endpoint(
    company_id: str, endpoint_id: str, body: EndpointPatch, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    _platform_admin(request)
    row = await _endpoint(session, company_id, endpoint_id)
    if body.url is not None:
        row.url = await _checked(body.url)
    if body.enabled is not None:
        row.enabled = body.enabled
    if body.events is not None:
        row.events = _checked_events(body.events)
    row.updated_at = utcnow()
    await session.commit()
    return await _public(session, row)


@router.post("/{company_id}/{endpoint_id}/rotate")
async def rotate_secret(company_id: str, endpoint_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    row = await _endpoint(session, company_id, endpoint_id)
    secret = new_secret()
    row.secret_enc = encrypt_text(request.app.state.settings, secret)
    row.updated_at = utcnow()
    await session.commit()
    return {**await _public(session, row), "secret": secret}


@router.post("/{company_id}/{endpoint_id}/test")
async def test_endpoint(company_id: str, endpoint_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    row = await _endpoint(session, company_id, endpoint_id)
    await send_test(session, row)
    return await _public(session, row)


@router.delete("/{company_id}/{endpoint_id}")
async def remove_endpoint(company_id: str, endpoint_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    row = await _endpoint(session, company_id, endpoint_id)
    await session.execute(delete(WebhookDelivery).where(WebhookDelivery.endpoint_id == row.id))
    await session.delete(row)
    await session.commit()
    return {"ok": True}
