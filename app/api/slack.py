"""The platform's one Slack app: installing it for a company, and its events for every company."""

from __future__ import annotations

import json
import logging
import re
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.connect_link import SLACK, _page, _platform_browser, link_state, read_link, set_link
from app.api.onboarding import _company, _platform_admin
from app.channels import slack
from app.channels.chat import queue_inbound
from app.db.models import SlackWorkspace, utcnow
from app.deps import get_session, identify
from app.knowledge.sanitize import clean_text
from app.oauth.flow import read_state
from app.queue.jobs import SLACK_ACTION, SLACK_EVENT
from app.security.crypto import decrypt_text, encrypt_text

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/slack", dependencies=[Depends(identify)])
public_router = APIRouter()


async def _workspace(session: AsyncSession, company_id: str) -> SlackWorkspace | None:
    return await session.scalar(select(SlackWorkspace).where(SlackWorkspace.company_id == company_id))


async def _status(request: Request, session: AsyncSession, company_id: str) -> dict:
    """The bot token never leaves the server."""
    settings = request.app.state.settings
    _row, config = await _company(session, company_id)
    workspace = await _workspace(session, company_id)
    return {
        "configured": settings.slack_configured,
        "connected": workspace is not None,
        "team_name": workspace.team_name if workspace else "",
        "link": link_state(settings, config, SLACK),
        "interactivity_url": f"{(settings.public_base_url or 'http://127.0.0.1:8000').rstrip('/')}/public/slack/interactions",
    }


async def _revoke_token(request: Request, workspace: SlackWorkspace) -> bool:
    try:
        await slack.call("auth.revoke", decrypt_text(request.app.state.settings, workspace.bot_token_enc))
    except Exception as exc:  # an app already removed in Slack must not keep the workspace from being disconnected
        logger.warning("Could not revoke the Slack token for company %s: %s", workspace.company_id, exc)
        return False
    return True


@router.get("/{company_id}")
async def status(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    return await _status(request, session, company_id)


@router.post("/{company_id}/link")
async def make_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    settings = request.app.state.settings
    if not settings.slack_configured:
        raise HTTPException(status_code=400, detail="Slack is not configured on this server.")
    if not settings.api_key:
        raise HTTPException(status_code=400, detail="Set API_KEY before making a connect link.")
    _row, config = await _company(session, company_id)
    set_link(config, keep=True, platform=SLACK)
    await session.commit()
    return await _status(request, session, company_id)


@router.delete("/{company_id}/link")
async def revoke_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    _row, config = await _company(session, company_id)
    set_link(config, keep=False, platform=SLACK)
    await session.commit()
    return await _status(request, session, company_id)


@router.delete("/{company_id}")
async def disconnect(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    workspace = await _workspace(session, company_id)
    if workspace is None:
        raise HTTPException(status_code=404, detail="This company has no Slack workspace.")
    await _revoke_token(request, workspace)
    await session.delete(workspace)
    await session.commit()
    return await _status(request, session, company_id)


@public_router.get("/slack/oauth/callback")
async def installed(
    request: Request,
    session: AsyncSession = Depends(get_session),
    code: str | None = None,
    state: str | None = None,
) -> HTMLResponse:
    """Slack's consent screen came back. The workspace goes to the company of the connect link."""
    settings = request.app.state.settings

    def page(key: str, status_code: int = 200) -> HTMLResponse:
        return _page(request, key, status=status_code, platform=SLACK)

    try:
        payload = read_state(settings.api_key, state or "", platform=SLACK)
        token = str(payload["link"])
    except (ValueError, KeyError):
        return page("invalid", 410)
    found = await read_link(session, settings.api_key, token, SLACK)
    if found is None or found[0] != payload["customer_id"]:
        return page("invalid", 410)
    company_id = found[0]
    if await _platform_browser(request, session, company_id):
        return page("admin", 403)
    if not code or not settings.slack_configured:
        return page("failed", 400)
    base = (settings.public_base_url or "http://127.0.0.1:8000").rstrip("/")
    try:
        granted = await slack.call(
            "oauth.v2.access",
            data={
                "client_id": settings.slack_client_id.strip(),
                "client_secret": settings.slack_client_secret.strip(),
                "code": code,
                "redirect_uri": f"{base}/slack/oauth/callback",
            },
        )
        team_id = str(granted["team"]["id"])
        team_name = str(granted["team"].get("name") or "")[:200]
        bot_token = str(granted["access_token"])
        bot_user_id = str(granted["bot_user_id"])
    except (slack.SlackError, KeyError, TypeError) as exc:  # an organization-wide install has no team
        logger.warning("Slack install failed for company %s: %s", company_id, type(exc).__name__)
        return page("failed", 400)
    taken = await session.scalar(
        select(SlackWorkspace.id).where(SlackWorkspace.team_id == team_id, SlackWorkspace.company_id != company_id)
    )
    if taken:
        return page("slack_taken", 409)
    workspace = await _workspace(session, company_id)
    if workspace is None:
        workspace = SlackWorkspace(company_id=company_id)
        session.add(workspace)
    elif workspace.team_id != team_id:
        await _revoke_token(request, workspace)
    workspace.team_id = team_id
    workspace.team_name = team_name
    workspace.bot_user_id = bot_user_id
    workspace.bot_token_enc = encrypt_text(settings, bot_token)
    workspace.updated_at = utcnow()
    _row, config = await _company(session, company_id)
    set_link(config, keep=False, platform=SLACK)  # one connection per link
    try:
        await session.commit()
    except IntegrityError:  # another company took the workspace at the same moment
        await session.rollback()
        return page("slack_taken", 409)
    return page("done")


@public_router.post("/public/slack/events")
async def events(
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_slack_signature: str | None = Header(default=None),
    x_slack_request_timestamp: str | None = Header(default=None),
    x_slack_retry_num: str | None = Header(default=None),
) -> dict:
    """Check the signature and queue. The worker answers, since Slack waits only three seconds."""
    raw = await request.body()
    secret = request.app.state.settings.slack_signing_secret.strip()
    if not slack.signed(secret, x_slack_request_timestamp, raw, x_slack_signature):
        raise HTTPException(status_code=401, detail="Unknown webhook.")
    try:
        data = json.loads(raw)
        if data.get("type") == "url_verification":
            return {"challenge": str(data["challenge"])}
        # A retry of an event we already took would run the agent again.
        if x_slack_retry_num is not None or data.get("type") != "event_callback":
            return {"ok": True}
        team_id = str(data["team_id"])
        event = data["event"]
        kind = event.get("type")
        direct = kind == "message" and event.get("channel_type") == "im"
        if not (direct or kind == "app_mention"):
            return {"ok": True}
        if event.get("bot_id") or event.get("subtype") not in (None, "file_share"):
            return {"ok": True}
        user, channel, ts = str(event["user"]), str(event["channel"]), str(event["ts"])
        thread_ts = str(event.get("thread_ts") or ts)
        text = str(event.get("text") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"ok": True}
    workspace = await session.scalar(select(SlackWorkspace).where(SlackWorkspace.team_id == team_id))
    if workspace is None or user == workspace.bot_user_id:
        return {"ok": True}
    text = text.replace(f"<@{workspace.bot_user_id}>", " ")
    text = re.sub(r"<(https?://[^|>]+)(\|[^>]*)?>", r"\1", text)  # Slack wraps links
    text = re.sub(r"<mailto:[^|>]+\|([^>]*)>", r"\1", text)
    text = clean_text(text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")).strip()
    if text:
        await queue_inbound(
            session, SLACK_EVENT, "slack", workspace, f"{channel}:{ts}", f"{channel}:{thread_ts}",
            {"user": user, "channel": channel, "thread_ts": thread_ts, "text": text},
        )
    return {"ok": True}


_ACTIONS = ("approve", "reject", "accept", "revert")


@public_router.post("/public/slack/interactions")
async def interactions(
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_slack_signature: str | None = Header(default=None),
    x_slack_request_timestamp: str | None = Header(default=None),
) -> Response:
    """A pressed button. Signed like an event, and decided by the worker."""
    raw = await request.body()
    secret = request.app.state.settings.slack_signing_secret.strip()
    if not slack.signed(secret, x_slack_request_timestamp, raw, x_slack_signature):
        raise HTTPException(status_code=401, detail="Unknown webhook.")
    try:
        data = json.loads(parse_qs(raw.decode())["payload"][0])
        if data["type"] != "block_actions":
            return Response()
        team_id = str(data["team"]["id"])
        pressed = data["actions"][0]
        action, ref_id = str(pressed["action_id"]), str(pressed["value"])
        user, channel = str(data["user"]["id"]), str(data["channel"]["id"])
        ts = str(data["message"]["ts"])
        thread_ts = str(data["message"].get("thread_ts") or ts)
        press = f"{channel}:{ts}:{user}:{pressed['action_ts']}"
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return Response()
    workspace = await session.scalar(select(SlackWorkspace).where(SlackWorkspace.team_id == team_id))
    if workspace is not None and action in _ACTIONS:
        await queue_inbound(
            session, SLACK_ACTION, "slack", workspace, press, f"action:{channel}:{thread_ts}",
            {"action": action, "ref_id": ref_id, "user": user, "channel": channel, "thread_ts": thread_ts},
        )
    return Response()  # Slack expects an empty answer
