"""The platform's one Teams bot: linking a company's Microsoft tenant, the app package, and the messaging endpoint."""

from __future__ import annotations

import html
import json
import logging
import secrets
from datetime import timedelta, timezone
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.onboarding import _company, _platform_admin
from app.channels import teams
from app.channels.chat import queue_inbound
from app.channels.teams_cards import tenant_of
from app.db.models import TeamsTenant, utcnow
from app.deps import get_session, identify
from app.knowledge.sanitize import clean_text
from app.queue.jobs import TEAMS_ACTION, TEAMS_EVENT

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/teams", dependencies=[Depends(identify)])
public_router = APIRouter()

CODE_HOURS = 1
_ACTIONS = ("approve", "reject", "accept", "revert")


async def _status(request: Request, session: AsyncSession, company_id: str) -> dict:
    settings = request.app.state.settings
    await _company(session, company_id)
    row = await tenant_of(session, company_id)
    code, expires = "", ""
    if row is not None and row.link_code and row.link_expires_at:
        until = row.link_expires_at
        until = until if until.tzinfo else until.replace(tzinfo=timezone.utc)  # SQLite drops the zone
        if until > utcnow():
            code, expires = row.link_code, until.isoformat()
    base = (settings.public_base_url or "http://127.0.0.1:8000").rstrip("/")
    return {
        "configured": settings.teams_configured,
        "connected": bool(row and row.tenant_id),
        "tenant_id": (row.tenant_id if row else None) or "",
        "code": code,
        "code_expires_at": expires,
        "messaging_endpoint": f"{base}/public/teams/messages",
    }


def _configured(request: Request) -> None:
    if not request.app.state.settings.teams_configured:
        raise HTTPException(status_code=400, detail="Teams is not configured on this server.")


@router.get("/{company_id}")
async def status(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    return await _status(request, session, company_id)


@router.post("/{company_id}/code")
async def make_code(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    _configured(request)
    await _company(session, company_id)
    row = await tenant_of(session, company_id)
    if row is None:
        row = TeamsTenant(company_id=company_id)
        session.add(row)
    row.link_code = secrets.token_hex(8)
    row.link_expires_at = utcnow() + timedelta(hours=CODE_HOURS)
    row.updated_at = utcnow()
    await session.commit()
    return await _status(request, session, company_id)


@router.delete("/{company_id}")
async def unlink(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    row = await tenant_of(session, company_id)
    if row is None:
        raise HTTPException(status_code=404, detail="This company has no linked Microsoft Teams.")
    await session.delete(row)
    await session.commit()
    return await _status(request, session, company_id)


@router.get("/{company_id}/package")
async def package(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    _platform_admin(request)
    _configured(request)
    await _company(session, company_id)
    return Response(
        teams.app_package(request.app.state.settings),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="teams-app.zip"'},
    )


@public_router.post("/public/teams/messages")
async def messages(
    request: Request,
    session: AsyncSession = Depends(get_session),
    authorization: str | None = Header(default=None),
) -> dict:
    """Check the token and queue. The worker answers."""
    settings = request.app.state.settings
    if not settings.teams_configured:
        raise HTTPException(status_code=404, detail="Unknown webhook.")
    try:
        data = json.loads(await request.body())
        service_url = str(data["serviceUrl"])
    except (ValueError, KeyError, TypeError):
        raise HTTPException(status_code=400, detail="Unknown webhook.") from None
    try:
        genuine = await teams.verified(authorization, settings.teams_bot_app_id.strip(), service_url)
    except teams.TeamsError as exc:
        logger.warning("%s", exc)
        raise HTTPException(status_code=503, detail="Try again.") from None
    if not genuine:
        raise HTTPException(status_code=401, detail="Unknown webhook.")
    if not teams.allowed_service_url(service_url):
        raise HTTPException(status_code=403, detail="Unknown webhook.")
    try:
        if data.get("type") != "message" or data.get("channelId") != teams.CHANNEL_ID:
            return {}
        conversation = data["conversation"]
        chat_id, activity_id = str(conversation["id"]), str(data["id"])
        tenant_id = str(((data.get("channelData") or {}).get("tenant") or {}).get("id") or conversation["tenantId"])[:64]
        sender, bot = data["from"], str(data["recipient"]["id"])
        user = str(sender["id"])
        personal = conversation.get("conversationType") == "personal"
        value = data.get("value")
        text = str(data.get("text") or "")
        mentioned = False
        for entity in data.get("entities") or []:
            if entity.get("type") == "mention" and (entity.get("mentioned") or {}).get("id") == bot:
                mentioned = True
                text = text.replace(str(entity.get("text") or ""), " ") if entity.get("text") else text
        if user == bot or sender.get("role") == "bot":
            return {}
    except (KeyError, TypeError, AttributeError):
        return {}

    row = await session.scalar(select(TeamsTenant).where(TeamsTenant.tenant_id == tenant_id))
    if row is not None and row.service_url != service_url:
        row.service_url = service_url[:300]
        await session.commit()
    # The job id needs the sender's bot and company; a tenant that is not linked has no company yet.
    owner = row if row is not None else SimpleNamespace(id=tenant_id, company_id=None)
    event_id = f"{chat_id}:{activity_id}"
    common = {"tenant_id": tenant_id, "conversation": chat_id, "service_url": service_url, "user": user}

    if isinstance(value, dict) and value.get("teams_action") in _ACTIONS:  # a pressed card button
        if row is not None:
            await queue_inbound(
                session, TEAMS_ACTION, "teams", owner, event_id, f"action:{chat_id}",
                {**common, "action": value["teams_action"], "ref_id": str(value.get("ref_id") or "")},
            )
        return {}
    if not (personal or mentioned):
        return {}
    text = clean_text(html.unescape(text).replace("\xa0", " ")).strip()
    if text:
        await queue_inbound(
            session, TEAMS_EVENT, "teams", owner, event_id, chat_id, {**common, "personal": personal, "text": text}
        )
    return {}
