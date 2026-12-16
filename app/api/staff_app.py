"""Private API for the staff web app. The company comes from the session."""

from __future__ import annotations

import logging
import re
import asyncio
import json
from types import SimpleNamespace
from urllib.parse import parse_qs
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core import client_actions
from app.api.widgets import DisplayMode, HandoffMode, _branding, _origins, _public, _require_agent
from app.api.onboarding import new_company_id, website_url
from app.companies import current_company, load_company, overlay, save_company_config, seal_token
from app.security.crypto import decrypt_secrets, encrypt_secrets
from app.core.company_data import delete_company, export_company
from app.core.approvals import apply_edits, approval_line, publish_approval_event, reject_approval
from app.core.approval_auth import authorize_approval, authorize_reject, may_decide
from app.core.change_history import change_history
from app.core.changes import decide_changes
from app.core.runner import active_runs, run_agent
from app.core.run_log import costs_by_model
from app.connectors import api_import, get_company_api, sql_db
from app.connectors.api_connections import API_TOOL, PRIMARY, PRIMARY_NAME, ApiConnection, connection_settings, load_connections, slug_for
from app.connectors.mock_realty import REALTY_DATASET
from app.connectors.templates import TEMPLATES
from app.llm.gemini_client import GeminiNotConfigured
from app.core.permissions import path_allowed
from app.core.write_paths import WritePath, unclear_path
from app.connectors import mcp_client
from app.connectors.templates import LEAD_PRESETS
from app.core.leads import check_config as check_lead_config
from app.core.write_policy import WritePolicy, parse_policy
from app.db.models import (
    AgentRun,
    Approval,
    GeminiCall,
    ApprovalPolicy,
    Conversation,
    Customer,
    CustomerAgent,
    CustomerConfig,
    CustomerSource,
    Job,
    Message,
    Notification,
    Schedule,
    SourceSync,
    User,
    Widget,
    new_id,
    utcnow,
    ChangeRecord,
    CompanyApiConnection,
)
from app.db.repositories import (
    WEBSITE_PAGE_LIMIT_MAX,
    website_page_limit,
    connection_rows,
    create_conversation,
    customer_agent_names,
    delete_owned_chats,
    delete_owned_conversation,
    touch_conversation,
    customer_source_names,
    list_approvals,
    list_messages,
    save_customer,
)
from app.deps import get_session, identify, require_actor
from app.knowledge import records
from app.knowledge.records import Catalog
from app.knowledge.access import DATA_SOURCES, PLANNED_SOURCES, SOURCE_LABELS, effective_sources
from app.oauth.flow import PLATFORM_SOURCES, consent_url, sign_state, sources_for
from app.tools.email_tools import gmail_can_send
from app.queue.jobs import EXECUTE_APPROVAL, enqueue
from app.queue.schedules import next_cron
from app.schemas import InputDocument
from app.staff.access import COMPANY_ROLES, PLATFORM_ROLE, require_section, sections_for
from app.staff.invite_mail import queue_invite_email
from app.staff.login import INVITE_DAYS, ensure_embed_secret, issue_token
from app.staff.access import is_member
from app.staff.removal import is_last_admin, is_removed, remove_user
from app.staff.sessions import request_is_https, revoke_user_sessions
from app.staff.hebrew import localized
from app.widgets import frame_ancestors, new_identity_secret, new_public_key, seal_secret

logger = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(identify)])
_changes_lock = asyncio.Lock()


class NewChat(BaseModel):
    agent_name: str = Field(min_length=1)
    title: str | None = Field(default=None, max_length=200)


class RenameChat(BaseModel):
    title: str = Field(default="", max_length=200)


def _optional_title(value: str | None) -> str | None:
    text = " ".join((value or "").split())
    return text[:200] or None


class ChatIn(BaseModel):
    agent_name: str = Field(min_length=1)
    message: str = Field(min_length=1)
    conversation_id: str | None = None
    documents: list[InputDocument] = Field(default_factory=list)
    context: dict | None = None
    client: dict | None = None  # the Office task pane: its host and what it can do


class DecideIn(BaseModel):
    client: dict | None = None  # the Office task pane, which alone can undo its own Excel writes


class ApprovalEdit(BaseModel):
    edits: dict = Field(default_factory=dict)
    reason: str | None = None


class RejectIn(BaseModel):
    reason: str | None = None


class ReadIn(BaseModel):
    ids: list[str] = Field(default_factory=list)


class InviteIn(BaseModel):
    email: str = Field(min_length=3)
    role: str = Field(min_length=1)
    name: str = ""


class UserPatch(BaseModel):
    role: str | None = None
    active: bool | None = None
    allowed_agents: list[str] | None = None


class AgentToggle(BaseModel):
    enabled: bool


class PolicyIn(BaseModel):
    action: str = Field(min_length=1)
    approver_role: str = Field(min_length=1)
    conditions: dict = Field(default_factory=dict)


class ScheduleIn(BaseModel):
    agent_name: str | None = None
    job_kind: str | None = None
    cron: str = Field(min_length=1)
    timezone: str | None = None
    task: str | None = None
    enabled: bool = True


class PlaybookIn(BaseModel):
    playbook: str = Field(max_length=20_000)


class CompanyIn(BaseModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    agents: list[str] = Field(default_factory=list)


class SwitchIn(BaseModel):
    company_id: str  # empty: back to the platform view, with no company selected


class LeadConfigIn(BaseModel):
    enabled: bool = False
    auto: bool = False
    connection: str = Field(default="", max_length=40)
    method: str = Field(default="", max_length=10)
    path: str = Field(default="", max_length=300)
    body: str = Field(default="", max_length=4000)


class SettingsIn(BaseModel):
    name: str | None = None
    description: str | None = None
    website_url: str | None = None
    timezone: str | None = None
    business_hours: dict | None = None
    branding: dict | None = None
    custom_domains: list[str] | None = None
    embed_origins: list[str] | None = None
    embed_agent: str | None = None
    company_api_mode: str | None = None
    company_api_base_url: str | None = None
    company_api_token: str | None = None
    company_api_auth: str | None = None
    company_api_guide: str | None = None
    company_api_paths: list[str] | None = None
    company_api_dataset: str | None = None
    write_policy: WritePolicy | None = None
    company_api_write_paths: list[WritePath] | None = None
    company_api_catalogs: list[Catalog] | None = Field(default=None, max_length=20)
    company_api_name: str | None = Field(default=None, max_length=100)
    company_api_template: str | None = Field(default=None, max_length=40)
    extra_instructions: str | None = Field(default=None, max_length=4000)
    lead_config: LeadConfigIn | None = None


class ConnectIn(BaseModel):
    return_to: Literal["", "setup"] = ""  # the page to come back to after the consent screen


class FoldersIn(BaseModel):
    drive_folders: dict[str, str] = Field(default_factory=dict)


class MicrosoftFoldersIn(BaseModel):
    microsoft_folders: dict[str, str] = Field(default_factory=dict)


class WidgetIn(BaseModel):
    agent_name: str = Field(min_length=1)
    allowed_origins: list[str] = Field(default_factory=list)
    branding: dict = Field(default_factory=dict)
    greeting: str = ""
    language: str = "en"
    allow_guests: bool = True
    customer_signin: bool = False
    display_mode: DisplayMode = "bubble"
    auto_open: bool = False
    auto_open_delay: int = Field(default=5, ge=0, le=600)
    teaser_text: str = Field(default="", max_length=120)
    launcher_label: str = Field(default="", max_length=30)
    handoff_mode: HandoffMode = "team"
    handoff_email: str = Field(default="", max_length=320)
    handoff_whatsapp: str = Field(default="", max_length=40)
    active: bool = True


class ReviewIn(BaseModel):
    titles: list[str] = Field(default_factory=list)
    conversation_ids: list[str] = Field(default_factory=list)


class WidgetPatch(BaseModel):
    agent_name: str | None = None
    allowed_origins: list[str] | None = None
    branding: dict | None = None
    greeting: str | None = None
    language: str | None = None
    allow_guests: bool | None = None
    customer_signin: bool | None = None
    display_mode: DisplayMode | None = None
    auto_open: bool | None = None
    auto_open_delay: int | None = Field(default=None, ge=0, le=600)
    teaser_text: str | None = Field(default=None, max_length=120)
    launcher_label: str | None = Field(default=None, max_length=30)
    handoff_mode: HandoffMode | None = None
    handoff_email: str | None = Field(default=None, max_length=320)
    handoff_whatsapp: str | None = Field(default=None, max_length=40)
    active: bool | None = None
    rotate_identity_secret: bool = False


def _origin(request: Request) -> str:
    scheme = "https" if request_is_https(request) else request.url.scheme
    return f"{scheme}://{request.url.netloc}"


async def _ready(request: Request, session: AsyncSession, section: str) -> tuple:
    actor = require_actor(request.state.actor)
    if section != "admin" and not actor.customer_id:
        raise HTTPException(status_code=400, detail="Choose a company.")
    user = await session.get(User, actor.user_id)
    if user is None or not user.active:
        raise HTTPException(status_code=401, detail="Sign in again.")
    allowed = await sections_for(session, user, actor.customer_id or None)
    if actor.platform_admin and not actor.customer_id and section == "admin":
        return actor, user
    require_section(allowed, section)
    return actor, user


def _allowed_agent(user: User, name: str, enabled: list[str]) -> bool:
    if name not in enabled:
        return False
    extra = [item for item in (user.allowed_agents or []) if item]
    return not extra or name in extra


async def _embed_agent(request: Request, session: AsyncSession, actor, user: User, enabled: list[str]) -> str | None:
    """For an embedded session, the one agent it may use. None for normal sessions."""
    staff = request.state.staff_session
    if staff is None or not staff.embedded:
        return None
    config = await session.get(CustomerConfig, actor.customer_id)
    fixed = (config.embed_agent if config else "") or ""
    if fixed and _allowed_agent(user, fixed, enabled):
        return fixed
    return next((name for name in enabled if _allowed_agent(user, name, enabled)), "")


@router.get("/me")
async def me(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    from app.api.auth_staff import profile

    actor = require_actor(request.state.actor)
    if not actor.user_id:
        raise HTTPException(status_code=401, detail="Sign in again.")
    return await profile(session, request)


@router.post("/auth/switch")
async def switch_company(
    body: SwitchIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.api.auth_staff import profile

    actor = require_actor(request.state.actor)
    if not actor.platform_admin:
        raise HTTPException(status_code=403, detail="Platform admin role is required.")
    wanted = body.company_id.strip()
    if wanted and await session.get(Customer, wanted) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    staff = request.state.staff_session
    if staff is None:
        raise HTTPException(status_code=400, detail="Choose a company from the staff app.")
    staff.customer_id = wanted or None
    actor.customer_id = wanted
    user = await session.get(User, actor.user_id) if wanted else None
    if user is not None:
        user.last_company_id = wanted
    await session.commit()
    return await profile(session, request)


@router.post("/staff/review")
async def staff_review(
    body: ReviewIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> Response:
    actor, _user = await _ready(request, session, "admin")
    from app.review.export import export_review

    config = await session.get(CustomerConfig, actor.customer_id)
    zone = (config.timezone if config and config.timezone else "") or request.app.state.settings.timezone
    text = await export_review(
        session,
        customer_id=actor.customer_id,
        titles=body.titles,
        conversation_ids=body.conversation_ids,
        timezone_name=zone,
    )
    return Response(content=text, media_type="text/markdown; charset=utf-8")


@router.get("/staff/agents")
async def staff_agents(request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    actor, user = await _ready(request, session, "chat")
    enabled = await customer_agent_names(session, actor.customer_id) or []
    fixed = await _embed_agent(request, session, actor, user, enabled)
    listed = []
    for name in enabled:
        if not _allowed_agent(user, name, enabled) or (fixed is not None and name != fixed):
            continue
        agent = request.app.state.agents.get(name)
        if agent is None:
            continue
        listed.append({"name": agent.name, "title": agent.title, "description": agent.description})
    listed.sort(key=lambda item: (item["name"] != "orchestrator", item["title"]))
    return listed


@router.get("/staff/conversations")
async def staff_conversations(
    request: Request,
    q: str = Query(default=""),
    agent: str = Query(default=""),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    actor, _user = await _ready(request, session, "chat")
    stmt = (
        select(Conversation)
        .where(
            Conversation.customer_id == actor.customer_id,
            Conversation.user_id == actor.user_id,
            Conversation.parent_conversation_id.is_(None),
        )
        .order_by(Conversation.updated_at.desc())
        .limit(50)
    )
    chosen = agent.strip()
    if chosen:
        stmt = stmt.where(Conversation.agent_name == chosen)
    result = await session.execute(stmt)
    needle = q.strip().lower()
    rows = []
    for item in result.scalars():
        title = item.title or item.agent_name
        if needle and needle not in title.lower() and needle not in item.agent_name.lower():
            continue
        rows.append(
            {
                "id": item.id,
                "agent_name": item.agent_name,
                "title": item.title or "",
                "status": item.status,
                "handled_by": item.handled_by,
                "channel": item.channel,
                "updated_at": item.updated_at.isoformat() if item.updated_at else "",
            }
        )
    return rows


@router.post("/staff/conversations")
async def staff_new_conversation(
    body: NewChat,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, user = await _ready(request, session, "chat")
    enabled = await customer_agent_names(session, actor.customer_id) or []
    fixed = await _embed_agent(request, session, actor, user, enabled)
    if fixed is not None and body.agent_name != fixed:
        raise HTTPException(status_code=403, detail="This chat can only use one agent.")
    if not _allowed_agent(user, body.agent_name, enabled):
        raise HTTPException(status_code=404, detail="This customer does not have this agent.")
    conversation = await create_conversation(
        session,
        customer_id=actor.customer_id,
        agent_name=body.agent_name,
        user_id=actor.user_id,
        trigger="chat",
        title=_optional_title(body.title),
    )
    return {"id": conversation.id, "title": conversation.title or ""}


@router.delete("/staff/conversations")
async def staff_delete_conversations(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, _user = await _ready(request, session, "chat")
    return await delete_owned_chats(session, customer_id=actor.customer_id, user_id=actor.user_id)


@router.delete("/staff/conversations/{conversation_id}")
async def staff_delete_conversation(
    conversation_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, _user = await _ready(request, session, "chat")
    removed = await delete_owned_conversation(
        session,
        customer_id=actor.customer_id,
        user_id=actor.user_id,
        conversation_id=conversation_id,
    )
    if not removed:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return {"deleted": True}


@router.patch("/staff/conversations/{conversation_id}")
async def staff_rename_conversation(
    conversation_id: str,
    body: RenameChat,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.api.conversations import _readable

    actor, _user = await _ready(request, session, "chat")
    conversation = await _readable(session, actor, conversation_id)
    conversation.title = _optional_title(body.title)
    await touch_conversation(session, conversation)
    return {"id": conversation.id, "title": conversation.title or ""}


def _without_mode(text: str) -> str:
    """The coach's mode line is for drafts, not for reading."""
    from app.api.drafts import split_mode  # drafts imports this module

    return split_mode(text)[2]


@router.get("/staff/conversations/{conversation_id}/messages")
async def staff_messages(
    conversation_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.api.conversations import _readable

    actor, _user = await _ready(request, session, "chat")
    conversation = await _readable(session, actor, conversation_id)
    messages = []
    coach = conversation.agent_name == "dating-coach"
    for row in await list_messages(session, conversation.id):
        content = row.content or {}
        if coach and row.role == "model" and row.type == "text":
            content = {**content, "text": _without_mode(str(content.get("text") or ""))}
        messages.append(
            {
                "id": row.id,
                "seq": row.seq,
                "role": row.role,
                "type": row.type,
                "content": content,
                "created_at": row.created_at.isoformat() if row.created_at else "",
            }
        )
    approvals = await list_approvals(session, customer_id=actor.customer_id, status=None, limit=100)
    badges = [
        {"action": row.action, **approval_line(row), "can_decide": await may_decide(session, actor, row)}
        for row in approvals
        if row.conversation_id == conversation.id or row.parent_conversation_id == conversation.id
    ]
    running = (
        await session.scalars(
            select(AgentRun.stop_requested).where(
                AgentRun.conversation_id == conversation.id,
                AgentRun.status == "running",
                AgentRun.id.in_(list(active_runs)),
            )
        )
    ).all()
    return {
        **await client_actions.for_pane(session, request, actor.user_id, conversation.id),
        "id": conversation.id,
        "title": conversation.title or "",
        "agent_name": conversation.agent_name,
        "match": coach and bool(conversation.thread_key),
        "handled_by": conversation.handled_by,
        "status": conversation.status,
        "running": bool(running),  # lets a reloaded page show the run and offer Stop
        "stopping": any(running),
        "messages": messages,
        "approvals": badges,
    }


@router.post("/staff/conversations/{conversation_id}/stop")
async def staff_stop(
    conversation_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Ask the running run of this conversation to stop before its next step."""
    actor, user = await _ready(request, session, "chat")
    conversation = await session.get(Conversation, conversation_id)
    if (
        conversation is None
        or conversation.customer_id != actor.customer_id
        or not (
            conversation.user_id == actor.user_id
            or actor.platform_admin
            or "admin" in await sections_for(session, user, actor.customer_id)
        )
    ):
        raise HTTPException(status_code=404, detail="Conversation not found.")
    changed = await session.execute(
        update(AgentRun)
        .where(AgentRun.conversation_id == conversation.id, AgentRun.status == "running")
        .values(stop_requested=True)
    )
    await session.commit()
    return {"stopping": changed.rowcount > 0}


@router.get("/staff/changes")
async def staff_change_history(
    request: Request,
    status: Literal["", "applied", "accepted", "reverted", "revert_conflict"] = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    page: int = Query(default=1, ge=1, le=100000),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """The company's changes, for managers and admins."""
    actor, user = await _ready(request, session, "reports")
    found = await change_history(
        session, actor.customer_id, status=status,
        start=_parse_day(date_from), end=_parse_day(date_to, end=True), page=page,
    )
    for item in found["items"]:
        item["link"] = await _conversation_link(session, actor, item.pop("conversation"))
    return found


async def _conversation_link(session: AsyncSession, actor, conversation: Conversation) -> str:
    """Where this person can read the chat, or nothing: another person's private chat stays private."""
    from app.api.conversations import _readable

    if conversation.user_id == actor.user_id:
        return f"/chat?conversation={conversation.id}"
    try:
        await _readable(session, actor, conversation.id)
    except HTTPException:
        return ""
    return f"/inbox?conversation={conversation.id}"


async def _may_decide(session: AsyncSession, actor, user: User, conversation_id: str) -> None:
    """Managers and admins decide any of their company's changes; others only in a chat they can read."""
    from app.api.conversations import _readable

    conversation = await session.get(Conversation, conversation_id)
    if conversation is not None and conversation.customer_id == actor.customer_id:
        if actor.platform_admin or "reports" in await sections_for(session, user, actor.customer_id):
            return
    await _readable(session, actor, conversation_id)


_CLAIM_MINUTES = 10  # a decision older than this was cut off, and may be taken again


async def decide_message(
    session: AsyncSession, settings, actor, user: User, message_id: str, *, accept: bool, pane=None
) -> dict:
    """Accept or reject one changes message, from the staff app or Slack."""
    async with _changes_lock:  # one decision at a time, so nothing is reverted twice
        message = await session.get(Message, message_id, populate_existing=True)
        if message is None or message.type != "changes":
            raise HTTPException(status_code=404, detail="Changes not found.")
        await _may_decide(session, actor, user, message.conversation_id)
        # The lock is per process, and Slack decisions run in the worker, so the message is also claimed.
        claimed = await session.execute(
            update(Message)
            .where(
                Message.id == message_id,
                or_(Message.deciding_at.is_(None), Message.deciding_at < utcnow() - timedelta(minutes=_CLAIM_MINUTES)),
            )
            .values(deciding_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        if claimed.rowcount != 1:
            raise HTTPException(status_code=409, detail="These changes were already decided.")
        try:
            message = await session.get(Message, message_id, populate_existing=True)
            if (message.content or {}).get("decision"):
                raise HTTPException(status_code=409, detail="These changes were already decided.")
            company = await load_company(session, settings, actor.customer_id)
            bound = overlay(settings, company)
            token = current_company.set(company)
            pane_ctx = SimpleNamespace(session=session, conversation_id=message.conversation_id, run_id="", pane=pane)
            try:
                return await decide_changes(
                    session, message=message, company=company, settings=bound,
                    accept=accept, user_id=actor.user_id, pane_ctx=pane_ctx,
                )
            finally:
                current_company.reset(token)
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.execute(
                update(Message).where(Message.id == message_id).values(deciding_at=None)
                .execution_options(synchronize_session=False)
            )
            await session.commit()


@router.post("/staff/changes/{message_id}/{verdict}")
async def staff_decide_changes(
    message_id: str,
    verdict: Literal["accept", "reject"],
    request: Request,
    body: DecideIn | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, user = await _ready(request, session, "chat")
    if request.state.staff_session is None:
        raise HTTPException(status_code=403, detail="Sign in to the staff app to do this.")
    pane = client_actions.pane_from(request, body.client if body else None)
    content = await decide_message(
        session, request.app.state.settings, actor, user, message_id, accept=verdict == "accept", pane=pane
    )
    return {"id": message_id, "content": content}


@router.post("/staff/conversations/{conversation_id}/messages")
async def staff_send(
    conversation_id: str,
    body: ChatIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, user = await _ready(request, session, "chat")
    enabled = await customer_agent_names(session, actor.customer_id) or []
    fixed = await _embed_agent(request, session, actor, user, enabled)
    if fixed is not None and body.agent_name != fixed:
        raise HTTPException(status_code=403, detail="This chat can only use one agent.")
    if not _allowed_agent(user, body.agent_name, enabled):
        raise HTTPException(status_code=404, detail="This customer does not have this agent.")
    if len(body.documents) > 5:
        raise HTTPException(status_code=400, detail="Attach up to 5 files.")
    agent = request.app.state.agents.get(body.agent_name)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    staff = request.state.staff_session
    context = dict((staff.page_context if staff else None) or {})
    context.update(body.context or {})
    context.pop("customer_id", None)
    context.pop("buyer_id", None)
    try:
        result = await run_agent(
            session=session,
            agent=agent,
            settings=request.app.state.settings,
            registry=request.app.state.registry,
            gemini=request.app.state.gemini,
            agents=request.app.state.agents,
            customer_id=actor.customer_id,
            conversation_id=conversation_id or body.conversation_id,
            user_id=actor.user_id,
            message=body.message,
            task=None,
            documents=[item.model_dump() for item in body.documents],
            context=context,
            trigger="chat",
            pane=client_actions.pane_from(request, body.client),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "id": result.conversation_id,
        "reply": _without_mode(result.reply) if body.agent_name == "dating-coach" else result.reply,
        "status": result.status,
        "handled_by": result.handled_by,
        "pending_approvals": result.pending_approvals,
        "steps": [{"name": step.name, "args": step.args, "result": step.result} for step in result.steps],
        "delegations": result.delegations,
    }


def _approval_visible(row: Approval, role: str, policies: list[ApprovalPolicy]) -> bool:
    if role in {PLATFORM_ROLE, "admin"}:
        return True
    matched = [item for item in policies if item.action in {row.action, "*"}]
    exact = [item for item in matched if item.action == row.action] or matched
    return any(item.approver_role == role for item in exact)


@router.get("/staff/approvals")
async def staff_approvals(
    request: Request,
    scope: str = Query(default="pending"),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    actor, user = await _ready(request, session, "approvals")
    status = "pending" if scope == "pending" else None
    rows = await list_approvals(session, customer_id=actor.customer_id, status=status, limit=100)
    result = await session.execute(select(ApprovalPolicy).where(ApprovalPolicy.customer_id == actor.customer_id))
    policies = list(result.scalars())
    visible = [row for row in rows if _approval_visible(row, user.role, policies)]
    if scope == "history":
        visible = [row for row in visible if row.status != "pending"]
    return [_approval_out(row) for row in visible]


def _approval_out(row: Approval) -> dict:
    return {
        "id": row.id,
        "agent_name": row.agent_name,
        "conversation_id": row.parent_conversation_id or row.conversation_id,
        "action": row.action,
        "payload": row.payload or {},
        "summary": row.summary,
        "status": row.status,
        "result": row.result,
        "requested_by": str((row.payload or {}).get("_user_id") or ""),
        "decided_by": row.decided_by,
        "created_at": row.created_at.isoformat() if row.created_at else "",
        "decided_at": row.decided_at.isoformat() if row.decided_at else "",
    }


@router.get("/staff/approvals/{approval_id}")
async def staff_approval(
    approval_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, user = await _ready(request, session, "approvals")
    row = await session.get(Approval, approval_id)
    if row is None or row.customer_id != actor.customer_id:
        raise HTTPException(status_code=404, detail="Approval not found.")
    policies = list(
        (await session.execute(select(ApprovalPolicy).where(ApprovalPolicy.customer_id == actor.customer_id))).scalars()
    )
    if not _approval_visible(row, user.role, policies):
        raise HTTPException(status_code=403, detail="Your role cannot see this approval.")
    return _approval_out(row)


async def pending_approval(session: AsyncSession, actor, approval_id: str) -> Approval:
    row = await session.get(Approval, approval_id)
    if row is None or row.customer_id != actor.customer_id:
        raise HTTPException(status_code=404, detail="Approval not found.")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail=f"Approval is already {row.status}.")
    return row


async def _claim(session: AsyncSession, row: Approval, status: str) -> None:
    """Take a pending approval, so two decisions at the same moment cannot both act. The caller commits."""
    taken = await session.execute(
        update(Approval)
        .where(Approval.id == row.id, Approval.status == "pending")
        .values(status=status)
        .execution_options(synchronize_session=False)
    )
    if taken.rowcount != 1:
        await session.rollback()
        await session.refresh(row)
        raise HTTPException(status_code=409, detail=f"Approval is already {row.status}.")


async def approve_pending(session: AsyncSession, actor, row: Approval, edits: dict | None = None) -> None:
    """Approve and queue the action, from the staff app or Slack."""
    await authorize_approval(session, actor, row)
    await _claim(session, row, "approved")
    row.payload = apply_edits(row.payload, edits)
    flag_modified(row, "payload")
    row.status = "approved"
    row.decided_by = actor.user_id
    row.decided_at = utcnow()
    text = f"{row.summary} Status: approved."
    await publish_approval_event(
        session,
        row,
        text=text,
        template="approval_finished",
        data={"summary": row.summary, "status": "approved"},
        user_id=str((row.payload or {}).get("_user_id") or ""),
    )
    await enqueue(
        session,
        EXECUTE_APPROVAL,
        {"approval_id": row.id, "decided_by": actor.user_id},
        customer_id=row.customer_id,
        max_attempts=1,
    )


async def reject_pending(session: AsyncSession, actor, row: Approval, reason: str | None) -> Approval:
    """Reject and resume the run, from the staff app or Slack."""
    await authorize_reject(session, actor, row)
    await _claim(session, row, "rejected")
    updated = await reject_approval(session, row, decided_by=actor.user_id, reason=reason)
    text = f"Rejected: {updated.summary} {reason or ''}".strip()
    requester = str((updated.payload or {}).get("_user_id") or "")
    await publish_approval_event(
        session,
        updated,
        text=text,
        template="approval_rejected",
        data={"summary": updated.summary, "reason": reason or ""},
        user_id=requester or actor.user_id,
    )
    await session.commit()
    return updated


@router.post("/staff/approvals/{approval_id}/approve")
async def staff_approve(
    approval_id: str,
    body: ApprovalEdit,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, _user = await _ready(request, session, "approvals")
    row = await pending_approval(session, actor, approval_id)
    await approve_pending(session, actor, row, body.edits)
    return _approval_out(row)


@router.post("/staff/approvals/{approval_id}/reject")
async def staff_reject(
    approval_id: str,
    body: RejectIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, _user = await _ready(request, session, "approvals")
    row = await pending_approval(session, actor, approval_id)
    return _approval_out(await reject_pending(session, actor, row, body.reason))


@router.post("/staff/approvals/{approval_id}/retry")
async def staff_retry(
    approval_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Run a failed approval again. The same row is reused."""
    actor, _user = await _ready(request, session, "approvals")
    row = await session.get(Approval, approval_id)
    if row is None or row.customer_id != actor.customer_id:
        raise HTTPException(status_code=404, detail="Approval not found.")
    if row.status != "failed":
        raise HTTPException(status_code=409, detail=f"Approval is already {row.status}.")
    await authorize_approval(session, actor, row)
    row.status = "approved"
    row.result = None
    row.decided_by = actor.user_id
    row.decided_at = utcnow()
    flag_modified(row, "result")
    text = f"{row.summary} Status: approved."
    await publish_approval_event(
        session,
        row,
        text=text,
        template="approval_finished",
        data={"summary": row.summary, "status": "approved"},
        user_id=str((row.payload or {}).get("_user_id") or ""),
    )
    await enqueue(
        session,
        EXECUTE_APPROVAL,
        {"approval_id": row.id, "decided_by": actor.user_id},
        customer_id=row.customer_id,
        max_attempts=1,
    )
    return _approval_out(row)


@router.get("/staff/notifications")
async def staff_notifications(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    actor = require_actor(request.state.actor)
    result = await session.execute(
        select(Notification)
        .where(
            Notification.customer_id == actor.customer_id,
            Notification.user_id == actor.user_id,
            Notification.channel == "in_app",
        )
        .order_by(Notification.created_at.desc())
        .limit(50)
    )
    rows = list(result.scalars())
    return {
        "unread": sum(1 for row in rows if row.status != "read"),
        "notifications": [
            {
                "id": row.id,
                "template": row.template,
                "body": row.body,
                "status": row.status,
                "conversation_id": row.conversation_id,
                "href": await _notification_href(session, row),
                "created_at": row.created_at.isoformat() if row.created_at else "",
            }
            for row in rows
        ],
    }


async def _notification_href(session: AsyncSession, row: Notification) -> str:
    data = row.data or {}
    approval_id = str(data.get("approval_id") or "")
    if not approval_id and (row.template or "").startswith("approval") and row.conversation_id:
        found = await session.scalar(
            select(Approval.id)
            .where(
                Approval.customer_id == row.customer_id,
                (Approval.conversation_id == row.conversation_id) | (Approval.parent_conversation_id == row.conversation_id),
            )
            .order_by(Approval.created_at.desc())
        )
        approval_id = found or ""
    if approval_id:
        return f"/approvals/{approval_id}"
    if row.conversation_id:
        return f"/inbox?conversation={row.conversation_id}"
    return ""


@router.post("/staff/notifications/read")
async def staff_read(
    body: ReadIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor = require_actor(request.state.actor)
    result = await session.execute(
        select(Notification).where(
            Notification.customer_id == actor.customer_id,
            Notification.user_id == actor.user_id,
            Notification.channel == "in_app",
        )
    )
    wanted = set(body.ids)
    for row in result.scalars():
        if not wanted or row.id in wanted:
            row.status = "read"
    await session.commit()
    return {"status": "read"}


@router.get("/staff/worker")
async def staff_worker(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    await _ready(request, session, "admin")
    row = await session.get(Job, "worker-heartbeat")
    running = False
    if row is not None and row.finished_at is not None:
        finished = row.finished_at
        if finished.tzinfo is None:
            finished = finished.replace(tzinfo=timezone.utc)
        running = (utcnow() - finished).total_seconds() < 90
    return {"running": running}


@router.get("/staff/reports/outputs")
async def report_outputs(request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    actor, _user = await _ready(request, session, "reports")
    result = await session.execute(
        select(Conversation)
        .where(Conversation.customer_id == actor.customer_id, Conversation.trigger == "event")
        .order_by(Conversation.created_at.desc())
        .limit(40)
    )
    listed = []
    for conversation in result.scalars():
        snippet = ""
        for message in reversed(await list_messages(session, conversation.id)):
            if message.role == "model" and message.type == "text":
                snippet = str((message.content or {}).get("text") or "")[:500]
                break
        listed.append(
            {
                "id": conversation.id,
                "agent_name": conversation.agent_name,
                "title": conversation.title or conversation.agent_name,
                "created_at": conversation.created_at.isoformat() if conversation.created_at else "",
                "snippet": snippet,
            }
        )
    return listed


@router.get("/staff/reports/runs")
async def report_runs(
    request: Request,
    agent: str = Query(default=""),
    user_id: str = Query(default=""),
    status: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    actor, _user = await _ready(request, session, "reports")
    stmt = select(AgentRun, Conversation.user_id).join(Conversation, Conversation.id == AgentRun.conversation_id)
    stmt = stmt.where(AgentRun.customer_id == actor.customer_id)
    if agent:
        stmt = stmt.where(AgentRun.agent_name == agent)
    if status:
        stmt = stmt.where(AgentRun.status == status)
    if user_id:
        stmt = stmt.where(Conversation.user_id == user_id)
    start = _parse_day(date_from)
    end = _parse_day(date_to, end=True)
    if start:
        stmt = stmt.where(AgentRun.started_at >= start)
    if end:
        stmt = stmt.where(AgentRun.started_at <= end)
    stmt = stmt.order_by(AgentRun.started_at.desc()).limit(100)
    found = list((await session.execute(stmt)).all())
    by_run: dict[str, list] = {}
    run_ids = [run.id for run, _owner in found]
    if run_ids:
        calls = (
            await session.execute(select(GeminiCall).where(GeminiCall.run_id.in_(run_ids)).order_by(GeminiCall.call_number))
        ).scalars().all()
        for call in calls:
            by_run.setdefault(call.run_id, []).append(call)
    rows = []
    for run, owner in found:
        models = costs_by_model(by_run.get(run.id, []))
        rows.append(
            {
                "id": run.id,
                "agent_name": run.agent_name,
                "user_id": owner,
                "status": run.status,
                "trigger": run.trigger,
                "steps": run.steps,
                "input_tokens": run.input_tokens or 0,
                "output_tokens": run.output_tokens or 0,
                "thinking_tokens": run.thinking_tokens or 0,
                "cached_tokens": run.cached_tokens or 0,
                "cost": run.cost,
                "models": models,
                "error": run.error or "",
                "started_at": run.started_at.isoformat() if run.started_at else "",
            }
        )
    return rows


def _parse_day(value: str, end: bool = False) -> datetime | None:
    if not value:
        return None
    try:
        day = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if end and len(value) <= 10:
        day = day.replace(hour=23, minute=59, second=59)
    return day


@router.get("/staff/reports/usage")
async def report_usage(
    request: Request,
    month: str = Query(default=""),
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, _user = await _ready(request, session, "reports")
    start, end = _month_bounds(month)
    calls = list(
        (
            await session.execute(
                select(GeminiCall)
                .join(AgentRun, AgentRun.id == GeminiCall.run_id)
                .where(
                    AgentRun.customer_id == actor.customer_id,
                    GeminiCall.started_at >= start,
                    GeminiCall.started_at < end,
                )
            )
        ).scalars().all()
    )
    run_agents = {
        run_id: name
        for run_id, name in (
            await session.execute(
                select(AgentRun.id, AgentRun.agent_name).where(
                    AgentRun.customer_id == actor.customer_id,
                    AgentRun.started_at >= start,
                    AgentRun.started_at < end,
                )
            )
        ).all()
    }
    by_model: dict[str, list] = {}
    by_agent: dict[str, list] = {}
    for call in calls:
        by_model.setdefault(call.model, []).append(call)
        by_agent.setdefault(run_agents.get(call.run_id, ""), []).append(call)
    models = []
    for grouped in by_model.values():
        models.extend(costs_by_model(grouped))
    models.sort(key=lambda item: item["model"])
    agents = []
    for name, grouped in sorted(by_agent.items()):
        summary = costs_by_model(grouped)
        known = all(item["cost"] is not None for item in summary)
        agents.append(
            {
                "agent_name": name,
                "runs": len({call.run_id for call in grouped}),
                "input_tokens": sum(item["input_tokens"] for item in summary),
                "output_tokens": sum(item["output_tokens"] for item in summary),
                "thinking_tokens": sum(item["thinking_tokens"] for item in summary),
                "estimated_cost": None if not known else round(sum(item["cost"] or 0 for item in summary), 6),
                "models": summary,
            }
        )
    known_total = all(item["cost"] is not None for item in models)
    total = None if not known_total else round(sum(item["cost"] or 0 for item in models), 6)
    return {"month": start.strftime("%Y-%m"), "agents": agents, "models": models, "estimated_cost": total}


def _month_bounds(month: str) -> tuple[datetime, datetime]:
    now = datetime.now(timezone.utc)
    if month:
        try:
            year, mon = [int(part) for part in month.split("-", 1)]
            start = datetime(year, mon, 1, tzinfo=timezone.utc)
        except ValueError:
            start = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
    else:
        start = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
    if start.month == 12:
        end = datetime(start.year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end = datetime(start.year, start.month + 1, 1, tzinfo=timezone.utc)
    return start, end


@router.get("/staff/users")
async def staff_users(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    actor, _user = await _ready(request, session, "admin")
    if not actor.customer_id:
        result = await session.execute(select(Customer).order_by(Customer.name))
        return {"users": [], "roles": list(COMPANY_ROLES), "companies": [{"id": row.id, "name": row.name} for row in result.scalars()]}
    result = await session.execute(select(User).where(User.customer_id == actor.customer_id).order_by(User.name))
    policies = await session.execute(select(ApprovalPolicy.approver_role).where(ApprovalPolicy.customer_id == actor.customer_id))
    roles = list(COMPANY_ROLES)
    for role in policies.scalars():
        if role not in roles and role != PLATFORM_ROLE:
            roles.append(role)
    people = [row for row in result.scalars() if row.role != PLATFORM_ROLE and not is_removed(row)]
    # A platform admin is warned before leaving a company without an admin of its own.
    last = {row.id for row in people if actor.platform_admin and await is_last_admin(session, row)}
    return {
        "users": [
            {
                "id": row.id,
                "last_admin": row.id in last,
                "name": row.name,
                "email": row.email or "",
                "role": row.role,
                "active": row.active,
                "allowed_agents": row.allowed_agents or [],
            }
            for row in people
        ],
        "roles": roles,
    }


@router.post("/staff/users/invite")
async def staff_invite(body: InviteIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    actor, _user = await _ready(request, session, "admin")
    if not actor.customer_id:
        raise HTTPException(status_code=400, detail="Choose a company.")
    email = body.email.strip().lower()
    role = body.role.strip()
    if "@" not in email or role == PLATFORM_ROLE:
        raise HTTPException(status_code=400, detail="Enter an email and a company role.")
    result = await session.execute(select(User).where(User.customer_id == actor.customer_id))
    for existing in result.scalars():
        if (existing.email or "").lower() == email:
            raise HTTPException(status_code=409, detail="That email is already at this company.")
    user = User(
        id=new_id(),
        customer_id=actor.customer_id,
        name=(body.name or email.split("@", 1)[0])[:200],
        role=role,
        email=email,
        active=False,
        allowed_agents=[],
    )
    session.add(user)
    await session.commit()
    raw = await issue_token(
        session,
        purpose="invite",
        email=email,
        minutes=INVITE_DAYS * 24 * 60,
        customer_id=actor.customer_id,
        user_id=user.id,
        role=role,
        name=user.name,
        secret=request.app.state.settings.api_key,
    )
    link = _origin(request) + "/app/sign-in?token=" + raw
    await queue_invite_email(session, request.app.state.settings, company_id=actor.customer_id, to=email, link=link)
    return {"status": "invited", "link": link}


@router.patch("/staff/users/{user_id}")
async def staff_user_patch(
    user_id: str,
    body: UserPatch,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, _user = await _ready(request, session, "admin")
    row = await session.get(User, user_id)
    if row is None or row.customer_id != actor.customer_id or row.role == PLATFORM_ROLE or is_removed(row):
        raise HTTPException(status_code=404, detail="User not found.")
    demoted = body.role is not None and body.role.strip() not in ("admin", PLATFORM_ROLE)
    if (demoted or body.active is False) and not actor.platform_admin and await is_last_admin(session, row):
        raise HTTPException(status_code=400, detail="You cannot remove the last admin.")
    if body.role is not None and body.role != PLATFORM_ROLE:
        row.role = body.role.strip()
    if body.allowed_agents is not None:
        row.allowed_agents = body.allowed_agents
    if body.active is not None:
        row.active = body.active
        if not body.active:
            await revoke_user_sessions(session, row.id)
    await session.commit()
    return {"id": row.id, "role": row.role, "active": row.active}


@router.delete("/staff/users/{user_id}")
async def staff_user_remove(user_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """Anonymise and deactivate a person. Their history stays."""
    actor, _user = await _ready(request, session, "admin")
    row = await session.get(User, user_id)
    if row is None or row.customer_id != actor.customer_id or row.role == PLATFORM_ROLE or is_removed(row):
        raise HTTPException(status_code=404, detail="User not found.")
    if row.id == actor.user_id:
        raise HTTPException(status_code=400, detail="You cannot remove yourself.")
    if not actor.platform_admin and await is_last_admin(session, row):
        raise HTTPException(status_code=400, detail="You cannot remove the last admin.")
    await remove_user(session, row)
    return {"removed": True}


@router.post("/staff/companies")
async def staff_create_company(
    body: CompanyIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor = require_actor(request.state.actor)
    if not actor.platform_admin:
        raise HTTPException(status_code=403, detail="Platform admin role is required.")
    try:
        customer = await save_customer(
            session,
            customer_id=body.id.strip(),
            name=body.name.strip(),
            agents=body.agents,
            sources=[],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"id": customer.id, "name": customer.name}


class DeleteCompanyIn(BaseModel):
    confirm: str


@router.get("/staff/company-export")
async def staff_company_export(
    request: Request,
    company_id: str = Query(default=""),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """One company's data as a ZIP. A company admin gets their own; a platform admin any."""
    actor, _user = await _ready(request, session, "admin")
    wanted = company_id.strip() or actor.customer_id
    if not actor.platform_admin and wanted != actor.customer_id:
        raise HTTPException(status_code=404, detail="Customer not found.")
    if await session.get(Customer, wanted) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    name = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "-_") else "_" for ch in wanted)
    return Response(
        content=await export_company(session, wanted),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}-export.zip"', "Cache-Control": "no-store"},
    )


@router.delete("/staff/companies/{company_id}")
async def staff_company_delete(
    company_id: str,
    body: DeleteCompanyIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor = require_actor(request.state.actor)
    if not actor.platform_admin:
        raise HTTPException(status_code=403, detail="Platform admin role is required.")
    if body.confirm != company_id:
        raise HTTPException(status_code=400, detail="Type the company id to confirm.")
    if await session.get(Customer, company_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    await delete_company(session, company_id)
    return {"deleted": company_id}


class QuickSetupIn(BaseModel):
    business_name: str = Field(min_length=1, max_length=200)
    website_url: str = Field(min_length=3, max_length=500)
    lead_email: str = Field(min_length=3, max_length=320)
    description: str = ""


@router.post("/staff/companies/quick-setup")
async def staff_quick_setup(
    body: QuickSetupIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Company, website sync and a website-assistant widget in one step. Platform admins only."""
    from urllib.parse import urlparse

    from app.knowledge.trigger import request_sync

    actor = require_actor(request.state.actor)
    if not actor.platform_admin:
        raise HTTPException(status_code=403, detail="Platform admin role is required.")
    name = body.business_name.strip()
    email = body.lead_email.strip()
    if "@" not in email:
        raise HTTPException(status_code=400, detail="Enter a valid lead email.")
    site = website_url(body.website_url)
    parsed = urlparse(site)
    company_id = await new_company_id(session, name)
    try:
        await save_customer(session, customer_id=company_id, name=name, agents=["website-assistant"], sources=["website"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await save_company_config(
        session,
        request.app.state.settings,
        company_id,
        {"website_url": site, "description": body.description.strip()},
        {},
    )
    jobs = await request_sync(session, company_id)
    secret = new_identity_secret()
    row = Widget(
        id=new_id(),
        company_id=company_id,
        public_key=new_public_key(),
        agent_name="website-assistant",
        allowed_origins=_origins([f"{parsed.scheme}://{parsed.netloc}"]),
        branding=_branding({}),
        greeting="Hello. How can we help?",
        language="en",
        allow_guests=True,
        identity_secret_enc=seal_secret(request.app.state.settings, secret),
        active=True,
        handoff_mode="notify",
        handoff_email=email,
    )
    session.add(row)
    await session.commit()
    base_url = request.app.state.settings.public_base_url.rstrip("/")
    return {
        "company_id": company_id,
        "widget_id": row.id,
        "public_key": row.public_key,
        "sync_job_id": jobs[-1].id if jobs else None,
        "snippet": f'<script src="{base_url}/widget.js" data-key="{row.public_key}" async></script>',
    }


@router.get("/staff/agents/admin")
async def staff_agent_admin(request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    actor, _user = await _ready(request, session, "admin")
    enabled = set(await customer_agent_names(session, actor.customer_id) or [])
    config = await session.get(CustomerConfig, actor.customer_id) if actor.customer_id else None
    listed = []
    for agent in request.app.state.agents.values():
        extra = {"playbook": (config.dating_playbook if config else "") or ""} if agent.name == "dating-coach" else {}
        listed.append(
            {
                **extra,
                "name": agent.name,
                "title": agent.title,
                "description": agent.description,
                "data_sources": await effective_sources(session, customer_id=actor.customer_id, user_id=None, agent=agent),
                "enabled": agent.name in enabled,
                "model": agent.model,
                "max_steps": agent.max_steps,
                "tools": agent.tools,
                "instructions": agent.instructions,
            }
        )
    return listed


@router.put("/staff/agents/dating-coach/playbook")
async def staff_save_playbook(body: PlaybookIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    actor, _user = await _ready(request, session, "admin")
    if "dating-coach" not in (await customer_agent_names(session, actor.customer_id) or []):
        raise HTTPException(status_code=400, detail="The dating coach is not enabled for this company.")
    config = await session.get(CustomerConfig, actor.customer_id)
    if config is None:
        config = CustomerConfig(customer_id=actor.customer_id)
        session.add(config)
    config.dating_playbook = body.playbook.strip()
    await session.commit()
    return {"playbook": config.dating_playbook}


@router.put("/staff/agents/{agent_name}")
async def staff_agent_toggle(
    agent_name: str,
    body: AgentToggle,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, _user = await _ready(request, session, "admin")
    if agent_name not in request.app.state.agents:
        raise HTTPException(status_code=404, detail="Agent not found.")
    existing = await session.get(CustomerAgent, {"customer_id": actor.customer_id, "agent_name": agent_name})
    if body.enabled and existing is None:
        session.add(CustomerAgent(customer_id=actor.customer_id, agent_name=agent_name))
    if not body.enabled and existing is not None:
        await session.delete(existing)
    await session.commit()
    return {"name": agent_name, "enabled": body.enabled}


@router.get("/staff/sources")
async def staff_sources(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    actor, _user = await _ready(request, session, "admin")
    enabled = set(await customer_source_names(session, actor.customer_id) or [])
    stored = {row.platform: row for row in await connection_rows(session, actor.customer_id)}
    syncs = {
        row.source: row
        for row in (
            await session.execute(select(SourceSync).where(SourceSync.customer_id == actor.customer_id))
        ).scalars()
    }
    company = await load_company(session, request.app.state.settings, actor.customer_id)
    page_limit = await website_page_limit(session, actor.customer_id)
    from app.knowledge.sync import setup_hints

    hints = setup_hints(request.app.state.settings, company, DATA_SOURCES)
    sources = []
    for name in DATA_SOURCES:
        sync = syncs.get(name)
        entry = (
            {
                "source": name,
                "label": SOURCE_LABELS.get(name, name),
                "enabled": name in enabled,
                "status": {"ok": "ready", "error": "failed"}.get(sync.status, sync.status) if sync else "idle",
                "items": sync.items if sync else 0,
                "processed": sync.processed if sync else 0,
                "failed": sync.failed if sync else 0,
                "error": localized(request, sync.error if sync else ""),
                "finished_at": sync.finished_at.isoformat() if sync and sync.finished_at else "",
                **(
                    {"page_limit": page_limit, "sitemap_pages": (sync.sitemap_pages if sync else 0) or 0}
                    if name == "website"
                    else {}
                ),
            }
        )
        # A queued or running sync keeps its status, so the page goes on polling.
        if name in hints and entry["status"] not in ("pending", "running"):
            entry.update(status="not_set_up", error=localized(request, hints[name]))
        sources.append(entry)
    for name in PLANNED_SOURCES:
        sources.append(
            {
                "source": name,
                "label": SOURCE_LABELS[name],
                "enabled": False,
                "status": "not_set_up",
                "items": 0,
                "processed": 0,
                "failed": 0,
                "error": localized(request, "Not set up yet"),
                "finished_at": "",
            }
        )
    connections = []
    for platform in ("google", "microsoft"):
        row = stored.get(platform)
        needs = row is not None and row.status == "needs_reconnect"
        scopes = row.scopes if row is not None else ""
        connections.append(
            {
                "platform": platform,
                "connected": bool(row and row.refresh_token and not needs),
                "needs_reconnect": needs,
                "can_send": gmail_can_send(scopes),
                "account_email": row.account_email if row else "",
            }
        )
    return {
        "sources": sources, "connections": connections, "drive_folders": company.drive_folders, "microsoft_folders": company.microsoft_folders,
        "google_direct": await _may_connect_google(session, actor, _user),
    }


async def _may_connect_google(session: AsyncSession, actor, user: User) -> bool:
    """A platform admin's own Google account may be attached only to a company they are a member of."""
    return not actor.platform_admin or await is_member(session, actor.customer_id, user.email)


@router.post("/staff/sources/{platform}/connect")
async def staff_connect(
    platform: str,
    request: Request,
    body: ConnectIn | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, _user = await _ready(request, session, "admin")
    if platform == "google" and not await _may_connect_google(session, actor, _user):  # the consent screen would attach the admin's own account to the customer
        raise HTTPException(status_code=403, detail="Send the customer a connect link from their setup page instead.")
    try:
        sources = sources_for(platform, list(PLATFORM_SOURCES[platform]))
        stored = {row.platform: row for row in await connection_rows(session, actor.customer_id)}
        granted = stored[platform].scopes if platform in stored else ""
        state = sign_state(
            request.app.state.settings.api_key, customer_id=actor.customer_id, platform=platform, sources=sources,
            return_to=body.return_to if body else "",
        )
        url = consent_url(request.app.state.settings, platform, sources, state, granted)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"url": url}


@router.post("/staff/sources/sync")
async def staff_sync(request: Request, source: str | None = None, session: AsyncSession = Depends(get_session)) -> dict:
    """Queue a sync of one enabled source, or of all of them."""
    actor, _user = await _ready(request, session, "admin")
    from app.knowledge.trigger import request_sync

    if source is not None and source not in (await customer_source_names(session, actor.customer_id) or []):
        raise HTTPException(status_code=404, detail="That source is not enabled.")
    await request_sync(session, actor.customer_id, [source] if source else None)
    return {"status": "queued"}


class PageLimitIn(BaseModel):
    page_limit: int = Field(ge=1, le=WEBSITE_PAGE_LIMIT_MAX)


@router.put("/staff/sources/website/limit")
async def staff_website_limit(body: PageLimitIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """Save how many website pages a sync reads, and queue a sync."""
    actor, _user = await _ready(request, session, "admin")
    row = await session.get(CustomerSource, (actor.customer_id, "website"))
    if row is None:
        raise HTTPException(status_code=404, detail="The website source is not enabled.")
    row.page_limit = body.page_limit
    from app.knowledge.trigger import request_sync

    await request_sync(session, actor.customer_id, ["website"])
    return {"page_limit": row.page_limit}


@router.put("/staff/sources/folders")
async def staff_folders(
    body: FoldersIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, _user = await _ready(request, session, "admin")
    import json

    await save_company_config(
        session,
        request.app.state.settings,
        actor.customer_id,
        {"drive_folders_json": json.dumps(body.drive_folders)},
        {},
    )
    return {"drive_folders": body.drive_folders}


@router.put("/staff/sources/microsoft-folders")
async def staff_microsoft_folders(
    body: MicrosoftFoldersIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Folder limits for OneDrive and SharePoint: a name for each folder, as driveId:itemId."""
    actor, _user = await _ready(request, session, "admin")
    import json

    cleaned = {name.strip(): value.strip() for name, value in body.microsoft_folders.items() if name.strip() and value.strip()}
    await save_company_config(
        session,
        request.app.state.settings,
        actor.customer_id,
        {"microsoft_folders_json": json.dumps(cleaned)},
        {},
    )
    return {"microsoft_folders": cleaned}


@router.get("/staff/policies")
async def staff_policies(request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    actor, _user = await _ready(request, session, "admin")
    result = await session.execute(select(ApprovalPolicy).where(ApprovalPolicy.customer_id == actor.customer_id))
    return [
        {"id": row.id, "action": row.action, "approver_role": row.approver_role, "conditions": row.conditions or {}}
        for row in result.scalars()
    ]


@router.post("/staff/policies")
async def staff_policy_create(
    body: PolicyIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, _user = await _ready(request, session, "admin")
    row = ApprovalPolicy(
        id=new_id(),
        customer_id=actor.customer_id,
        action=body.action.strip(),
        approver_role=body.approver_role.strip(),
        conditions=body.conditions or {},
    )
    session.add(row)
    await session.commit()
    return {"id": row.id, "action": row.action, "approver_role": row.approver_role, "conditions": row.conditions}


@router.delete("/staff/policies/{policy_id}", status_code=204)
async def staff_policy_delete(
    policy_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> None:
    actor, _user = await _ready(request, session, "admin")
    row = await session.get(ApprovalPolicy, policy_id)
    if row is None or row.customer_id != actor.customer_id:
        raise HTTPException(status_code=404, detail="Policy not found.")
    await session.delete(row)
    await session.commit()


@router.get("/staff/schedules")
async def staff_schedules(request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    actor, _user = await _ready(request, session, "admin")
    result = await session.execute(select(Schedule).where(Schedule.customer_id == actor.customer_id))
    return [
        {
            "id": row.id,
            "agent_name": row.agent_name,
            "job_kind": row.job_kind,
            "cron": row.cron,
            "timezone": row.timezone,
            "task": row.task or "",
            "enabled": row.enabled,
            "next_run_at": row.next_run_at.isoformat() if row.next_run_at else "",
        }
        for row in result.scalars()
    ]


@router.post("/staff/schedules")
async def staff_schedule_save(
    body: ScheduleIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    from croniter import croniter

    actor, _user = await _ready(request, session, "admin")
    agent_name = (body.agent_name or "").strip() or None
    job_kind = (body.job_kind or "").strip() or None
    if bool(agent_name) == bool(job_kind):
        raise HTTPException(status_code=400, detail="Set either an agent or a job kind.")
    if not croniter.is_valid(body.cron.strip()):
        raise HTTPException(status_code=400, detail="The cron expression is not valid.")
    config = await session.get(CustomerConfig, actor.customer_id)
    zone = (body.timezone or "").strip() or (config.timezone if config and config.timezone else "") or request.app.state.settings.timezone
    nxt = next_cron(body.cron.strip(), zone, utcnow())
    row = Schedule(
        id=new_id(),
        customer_id=actor.customer_id,
        agent_name=agent_name,
        job_kind=job_kind,
        cron=body.cron.strip(),
        timezone=zone,
        task=body.task,
        enabled=body.enabled,
        next_run_at=nxt,
    )
    session.add(row)
    await session.commit()
    return {"id": row.id}


@router.delete("/staff/schedules/{schedule_id}", status_code=204)
async def staff_schedule_delete(
    schedule_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> None:
    actor, _user = await _ready(request, session, "admin")
    row = await session.get(Schedule, schedule_id)
    if row is None or row.customer_id != actor.customer_id:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    await session.delete(row)
    await session.commit()


def _snippets(request: Request, key: str) -> dict:
    origin = _origin(request)
    return {
        "hosted": f"{origin}/c/{key}",
        "iframe": f'<iframe src="{origin}/c/{key}?mode=embed" style="width:100%;height:640px;border:0"></iframe>',
        "bubble": f'<script src="{origin}/widget.js" data-key="{key}" async></script>',
    }


@router.get("/staff/widgets")
async def staff_widgets(request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    actor, _user = await _ready(request, session, "admin")
    result = await session.execute(select(Widget).where(Widget.company_id == actor.customer_id))
    listed = []
    for row in result.scalars():
        body = _public(row)
        body["snippets"] = _snippets(request, row.public_key)
        body["frame_ancestors"] = frame_ancestors(row.allowed_origins or [])
        listed.append(body)
    return listed


@router.post("/staff/widgets")
async def staff_widget_create(
    body: WidgetIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, _user = await _ready(request, session, "admin")
    await _require_agent(session, actor.customer_id, body.agent_name.strip())
    secret = new_identity_secret()
    row = Widget(
        id=new_id(),
        company_id=actor.customer_id,
        public_key=new_public_key(),
        agent_name=body.agent_name.strip(),
        allowed_origins=_origins(body.allowed_origins),
        branding=_branding(body.branding),
        greeting=(body.greeting or "Hello. How can we help?").strip(),
        language=(body.language or "en").strip()[:16] or "en",
        allow_guests=body.allow_guests,
        customer_signin=body.customer_signin,
        display_mode=body.display_mode,
        auto_open=body.auto_open,
        auto_open_delay=body.auto_open_delay,
        teaser_text=body.teaser_text.strip(),
        launcher_label=body.launcher_label.strip(),
        handoff_mode=body.handoff_mode,
        handoff_email=body.handoff_email.strip(),
        handoff_whatsapp=body.handoff_whatsapp.strip(),
        identity_secret_enc=seal_secret(request.app.state.settings, secret),
        active=body.active,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    payload = _public(row, secret=secret)
    payload["snippets"] = _snippets(request, row.public_key)
    return payload


@router.patch("/staff/widgets/{widget_id}")
async def staff_widget_patch(
    widget_id: str,
    body: WidgetPatch,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, _user = await _ready(request, session, "admin")
    row = await session.get(Widget, widget_id)
    if row is None or row.company_id != actor.customer_id:
        raise HTTPException(status_code=404, detail="Widget not found.")
    secret = None
    if body.agent_name is not None:
        await _require_agent(session, actor.customer_id, body.agent_name.strip())
        row.agent_name = body.agent_name.strip()
    if body.allowed_origins is not None:
        row.allowed_origins = _origins(body.allowed_origins)
    if body.branding is not None:
        row.branding = _branding(body.branding)
    if body.greeting is not None:
        row.greeting = body.greeting.strip()
    if body.language is not None:
        row.language = body.language.strip()[:16] or "en"
    if body.customer_signin is not None:
        row.customer_signin = body.customer_signin
    if body.display_mode is not None:
        row.display_mode = body.display_mode
    if body.auto_open is not None:
        row.auto_open = body.auto_open
    if body.auto_open_delay is not None:
        row.auto_open_delay = body.auto_open_delay
    if body.teaser_text is not None:
        row.teaser_text = body.teaser_text.strip()
    if body.launcher_label is not None:
        row.launcher_label = body.launcher_label.strip()
    if body.handoff_mode is not None:
        row.handoff_mode = body.handoff_mode
    if body.handoff_email is not None:
        row.handoff_email = body.handoff_email.strip()
    if body.handoff_whatsapp is not None:
        row.handoff_whatsapp = body.handoff_whatsapp.strip()
    if body.allow_guests is not None:
        row.allow_guests = body.allow_guests
    if body.active is not None:
        row.active = body.active
    if body.rotate_identity_secret:
        secret = new_identity_secret()
        row.identity_secret_enc = seal_secret(request.app.state.settings, secret)
    row.updated_at = utcnow()
    await session.commit()
    await session.refresh(row)
    payload = _public(row, secret=secret)
    payload["snippets"] = _snippets(request, row.public_key)
    return payload


@router.get("/staff/settings")
async def staff_settings(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    actor, _user = await _ready(request, session, "admin")
    company = await session.get(Customer, actor.customer_id)
    config = await session.get(CustomerConfig, actor.customer_id)
    secret_set = bool(config and config.embed_secret_enc)
    return {
        "id": company.id if company else actor.customer_id,
        "name": company.name if company else "",
        "description": config.description if config else "",
        "website_url": (config.website_url if config else "") or "",
        "timezone": config.timezone if config else "",
        "business_hours": (config.business_hours if config else None) or {},
        "branding": (config.branding if config else None) or {},
        "custom_domains": list(config.custom_domains or []) if config else [],
        "embed_origins": list(config.embed_origins or []) if config else [],
        "embed_agent": (config.embed_agent if config else "") or "",
        "embed_secret_set": secret_set,
        "embed_path": "/app/embed/chat",
        "company_api_mode": (config.company_api_mode if config else "") or "mock",
        "company_api_dataset": (config.company_api_dataset if config else "") or "",
        "company_api_base_url": (config.company_api_base_url if config else "") or "",
        "company_api_auth": (config.company_api_auth if config else "") or "bearer",
        "company_api_guide": (config.company_api_guide if config else "") or "",
        "company_api_paths": list((config.company_api_paths if config else None) or []),
        "write_policy": parse_policy(config.write_policy if config else None).model_dump(),
        "connected_write_tools": [
            spec.name
            for spec in await mcp_client.company_specs(session, request.app.state.settings, company.id if company else actor.customer_id)
            if spec.side_effect
        ],
        "company_api_write_paths": list((config.company_api_write_paths if config else None) or []),
        "company_api_catalogs": list((config.company_api_catalogs if config else None) or []),
        "company_api_name": (config.company_api_name if config else "") or PRIMARY_NAME,
        "company_api_template": (config.company_api_template if config else "") or "",
        "company_api_present": _has_first_api(config),
        "company_api_connections": [
            {
                "id": item.id, "name": item.name, "tool": item.tool, "base_url": item.base_url, "auth": item.auth,
                "token_set": bool(item.token), "guide": item.guide, "paths": item.paths,
                "write_paths": item.write_paths, "catalogs": item.catalogs, "template": item.template,
                "kind": item.kind, "query_fields": item.query_fields, "mutation_fields": item.mutation_fields,
                "row_limit": item.row_limit,
            }
            for item in await load_connections(session, request.app.state.settings, actor.customer_id)
        ],
        "extra_instructions": (config.extra_instructions if config else "") or "",
        "lead_connections": [
            {"id": item.id, "name": item.name, "kind": item.kind, "template": item.template}
            for item in await _lead_connections(session, request.app.state.settings, actor.customer_id, config)
        ],
        "lead_config": {"enabled": False, "auto": False, "connection": "", "method": "", "path": "", "body": "", **dict((config.lead_config if config else None) or {})},
        "lead_presets": LEAD_PRESETS,
        "company_api_token_set": bool(
            config and config.secrets_enc and decrypt_secrets(request.app.state.settings, config.secrets_enc).get("company_api_token")
        ),
    }


@router.put("/staff/settings")
async def staff_settings_save(
    body: SettingsIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, _user = await _ready(request, session, "admin")
    company = await session.get(Customer, actor.customer_id)
    if company is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    if body.name:
        company.name = body.name.strip()[:200]
    values = {}
    if body.description is not None:
        values["description"] = body.description
    if body.extra_instructions is not None:
        values["extra_instructions"] = body.extra_instructions.strip()
    if body.website_url is not None:
        values["website_url"] = body.website_url.strip()
    if body.timezone is not None:
        values["timezone"] = body.timezone.strip()
    if body.business_hours is not None:
        values["business_hours"] = body.business_hours
    if body.branding is not None:
        values["branding"] = _branding(body.branding)
    if body.custom_domains is not None:
        values["custom_domains"] = _hosts(body.custom_domains)
    if body.embed_origins is not None:
        values["embed_origins"] = _origins(body.embed_origins)
    if body.embed_agent is not None:
        chosen = body.embed_agent.strip()
        if chosen and chosen not in (await customer_agent_names(session, actor.customer_id) or []):
            raise HTTPException(status_code=400, detail="Choose one of the enabled agents.")
        values["embed_agent"] = chosen
    if body.company_api_mode is not None:
        mode = body.company_api_mode.strip().lower()
        if mode not in {"mock", "live"}:
            raise HTTPException(status_code=400, detail="Mode must be mock or live.")
        values["company_api_mode"] = mode
    if body.company_api_dataset is not None:
        dataset = body.company_api_dataset.strip()
        if dataset not in {"", REALTY_DATASET}:
            raise HTTPException(status_code=400, detail=f"The mock dataset must be empty or {REALTY_DATASET}.")
        values["company_api_dataset"] = dataset
    if body.company_api_name is not None:
        values["company_api_name"] = body.company_api_name.strip()
    if body.company_api_template is not None:
        values["company_api_template"] = body.company_api_template.strip()
    if body.company_api_base_url is not None:
        values["company_api_base_url"] = body.company_api_base_url.strip()
    if body.company_api_auth is not None:
        values["company_api_auth"] = _api_auth(body.company_api_auth)
    if body.company_api_guide is not None:
        values["company_api_guide"] = body.company_api_guide
    if body.company_api_paths is not None:
        values["company_api_paths"] = [item.strip() for item in body.company_api_paths if item.strip()]
    if body.write_policy is not None:
        values["write_policy"] = body.write_policy.model_dump()
    if body.lead_config is not None:
        lead = body.lead_config.model_dump()
        problem = check_lead_config(
            lead,
            await _lead_connections(session, request.app.state.settings, actor.customer_id, await session.get(CustomerConfig, actor.customer_id)),
        )
        if problem:
            raise HTTPException(status_code=400, detail=problem)
        values["lead_config"] = {**lead, "method": lead["method"].strip().upper(), "path": lead["path"].strip(), "body": lead["body"].strip()}
    if body.company_api_write_paths is not None:
        values["company_api_write_paths"] = [item.model_dump(exclude_none=True) for item in body.company_api_write_paths]
    stored = await session.get(CustomerConfig, actor.customer_id)
    catalogs_before = list((stored.company_api_catalogs if stored else None) or [])
    if body.company_api_catalogs is not None:
        values["company_api_catalogs"] = [item.model_dump() for item in body.company_api_catalogs]
        paths = values.get("company_api_paths", list((stored.company_api_paths if stored else None) or []))
        if not all(records.allowed(item.path, paths) for item in body.company_api_catalogs):
            raise HTTPException(status_code=400, detail="Every catalog must be under one of the allowed API paths.")
    secrets = {"company_api_token": body.company_api_token.strip()} if body.company_api_token else {}
    await save_company_config(session, request.app.state.settings, actor.customer_id, values, secrets)
    catalogs = values.get("company_api_catalogs")
    if catalogs is not None and catalogs != catalogs_before:
        await records.apply_company_catalogs(session, actor.customer_id)
    await ensure_embed_secret(session, request.app.state.settings, actor.customer_id)
    return await staff_settings(request, session)


def _api_auth(value: str) -> str:
    auth = value.strip() or "bearer"
    if auth not in {"bearer", "basic", "none"} and not auth.startswith(("header:", "query:")):
        raise HTTPException(status_code=400, detail="Auth must be bearer, header:<Name>, query:<param>, basic or none.")
    return auth


async def _lead_connections(session, settings, customer_id: str, config: CustomerConfig | None) -> list[ApiConnection]:
    """What a lead can be pushed to: the primary Company API when it has an address, then the additional ones."""
    first = []
    if config is not None and (config.company_api_base_url or "").strip():
        first = [ApiConnection(id=PRIMARY, slug="", name=config.company_api_name or PRIMARY_NAME, template=config.company_api_template or "")]
    return [*first, *await load_connections(session, settings, customer_id)]


def _has_first_api(config: CustomerConfig | None) -> bool:
    """Whether the first connection is in use: a real address, or a demo that was filled in."""
    if config is None:
        return False
    if (config.company_api_base_url or "").strip():
        return True
    demo = (config.company_api_mode or "mock") == "mock"
    return demo and bool(config.company_api_guide or config.company_api_paths or config.company_api_dataset)


class ConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    base_url: str = Field(min_length=1, max_length=2000)
    auth: str = Field(default="bearer", max_length=200)
    token: str = ""
    guide: str = ""
    paths: list[str] = Field(default_factory=list)
    write_paths: list[WritePath] = Field(default_factory=list)
    catalogs: list[Catalog] = Field(default_factory=list, max_length=20)
    template: str = Field(default="", max_length=40)
    kind: Literal["rest", "graphql", "sql"] = "rest"
    row_limit: int = Field(default=200, ge=1, le=1000)
    query_fields: list[str] = Field(default_factory=list, max_length=200)
    mutation_fields: list[str] = Field(default_factory=list, max_length=200)


def _sql_url(body: ConnectionIn, values: dict, *, required: bool) -> None:
    """A SQL connection's URL is its secret. It must be PostgreSQL or MySQL; the address shown is only the kind."""
    if values.get("kind") != "sql":
        return
    url = body.token.strip()
    if not url and required:
        raise HTTPException(status_code=400, detail="A SQL connection needs its connection URL.")
    if url:
        try:
            values["base_url"] = sql_db.parse_url(url)[0]
        except sql_db.Refused as error:
            raise HTTPException(status_code=400, detail=str(error)) from error


def _connection_values(body: ConnectionIn) -> dict:
    name, base = body.name.strip(), body.base_url.strip()
    if not name or not base:
        raise HTTPException(status_code=400, detail="A connection needs a name and a base URL.")
    paths = [item.strip() for item in body.paths if item.strip()]
    if not all(records.allowed(item.path, paths) for item in body.catalogs):
        raise HTTPException(status_code=400, detail="Every catalog must be under one of the allowed API paths.")
    if body.kind == "sql":  # allowed tables and a row limit; the URL is the secret, checked where it is saved
        tables = [item.strip() for item in body.query_fields if item.strip()]
        if not tables or not all(sql_db.valid_table(item) for item in tables):
            raise HTTPException(status_code=400, detail="Give the allowed tables, as table or schema.table, one per line.")
        return {
            "name": name, "base_url": "sql", "auth": "none", "guide": body.guide, "paths": [], "write_paths": [],
            "catalogs": [], "template": "", "kind": "sql", "query_fields": tables, "mutation_fields": [],
            "row_limit": body.row_limit,
        }
    if body.kind == "graphql":  # root-field allow-lists instead of paths, mappings and catalogs
        names = [[item.strip() for item in raw if item.strip()] for raw in (body.query_fields, body.mutation_fields)]
        if not all(re.fullmatch(r"[_A-Za-z][_0-9A-Za-z]*", item) for group in names for item in group):
            raise HTTPException(status_code=400, detail="A GraphQL field name has letters, digits and underscores only.")
        return {
            "name": name, "base_url": base, "auth": _api_auth(body.auth), "guide": body.guide, "paths": [],
            "write_paths": [], "catalogs": [], "template": "", "kind": "graphql",
            "query_fields": names[0], "mutation_fields": names[1],
        }
    return {
        "name": name, "base_url": base, "auth": _api_auth(body.auth), "guide": body.guide, "paths": paths,
        "write_paths": [item.model_dump(exclude_none=True) for item in body.write_paths],
        "catalogs": [item.model_dump() for item in body.catalogs], "template": body.template.strip(),
    }


async def _connection_rows(session: AsyncSession, company_id: str) -> list[CompanyApiConnection]:
    query = select(CompanyApiConnection).where(CompanyApiConnection.customer_id == company_id)
    return list((await session.execute(query)).scalars())


async def _unused_name(session: AsyncSession, company_id: str, name: str, own: str = "") -> None:
    config = await session.get(CustomerConfig, company_id)
    taken = {row.name.lower() for row in await _connection_rows(session, company_id) if not row.removed and row.id != own}
    if _has_first_api(config):
        taken.add((config.company_api_name or PRIMARY_NAME).lower())
    if name.lower() in taken:
        raise HTTPException(status_code=400, detail="Another connection already has this name.")


@router.post("/staff/company-api/connections")
async def staff_api_connection_add(body: ConnectionIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """A new connection. A company without one gets it as the first, with the company_api_request tool."""
    actor, _user = await _ready(request, session, "admin")
    if await session.get(Customer, actor.customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    values = _connection_values(body)
    await _unused_name(session, actor.customer_id, values["name"])
    settings, token = request.app.state.settings, body.token.strip()
    _sql_url(body, values, required=True)
    if values.get("kind") not in ("graphql", "sql") and not _has_first_api(await session.get(CustomerConfig, actor.customer_id)):
        first = {f"company_api_{key}": value for key, value in values.items()}
        first.update(company_api_mode="live", company_api_dataset="")
        await save_company_config(session, settings, actor.customer_id, first, {"company_api_token": token})
    else:
        taken = {row.slug for row in await _connection_rows(session, actor.customer_id)}
        session.add(CompanyApiConnection(
            customer_id=actor.customer_id, slug=slug_for(values["name"], taken),
            token_enc=seal_token(settings, token), **values,
        ))
        await session.commit()
    if values["catalogs"]:
        await records.apply_company_catalogs(session, actor.customer_id)
    return await staff_settings(request, session)


async def _own_connection(session: AsyncSession, company_id: str, connection_id: str) -> CompanyApiConnection:
    row = await session.get(CompanyApiConnection, connection_id)
    if row is None or row.removed or row.customer_id != company_id:
        raise HTTPException(status_code=404, detail="Connection not found.")
    return row


@router.put("/staff/company-api/connections/{connection_id}")
async def staff_api_connection_save(
    connection_id: str, body: ConnectionIn, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    """Edit an additional connection. The tool name stays; an empty token keeps the stored one."""
    actor, _user = await _ready(request, session, "admin")
    row = await _own_connection(session, actor.customer_id, connection_id)
    values = _connection_values(body)
    _sql_url(body, values, required=False)
    await _unused_name(session, actor.customer_id, values["name"], row.id)
    changed = values["catalogs"] != list(row.catalogs or [])
    for key, value in values.items():
        setattr(row, key, value)
    if body.token.strip():
        row.token_enc = seal_token(request.app.state.settings, body.token.strip())
    await session.commit()
    if changed:
        await records.apply_company_catalogs(session, actor.customer_id)
    return await staff_settings(request, session)


@router.delete("/staff/company-api/connections/{connection_id}")
async def staff_api_connection_remove(
    connection_id: str, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    """Remove a connection and its secret. Its past changes can no longer be undone from here."""
    actor, _user = await _ready(request, session, "admin")
    if connection_id == PRIMARY:
        config = await session.get(CustomerConfig, actor.customer_id)
        if not _has_first_api(config):
            raise HTTPException(status_code=404, detail="Connection not found.")
        had_catalogs = bool(config.company_api_catalogs)
        config.company_api_mode, config.company_api_dataset = "live", ""
        config.company_api_base_url = config.company_api_guide = ""
        config.company_api_name = config.company_api_template = ""
        config.company_api_auth = "bearer"
        config.company_api_paths, config.company_api_write_paths, config.company_api_catalogs = [], [], []
        if config.secrets_enc:
            secrets = decrypt_secrets(request.app.state.settings, config.secrets_enc)
            secrets.pop("company_api_token", None)
            config.secrets_enc = encrypt_secrets(request.app.state.settings, secrets)
        # A later first connection takes the same tool name, so nothing old may reach it.
        await session.execute(
            update(ChangeRecord)
            .where(ChangeRecord.company_id == actor.customer_id, ChangeRecord.tool == API_TOOL)
            .values(reversible=False)
        )
        await session.execute(
            update(Approval)
            .where(Approval.customer_id == actor.customer_id, Approval.action == API_TOOL, Approval.status == "pending")
            .values(status="failed", result={"error": "This API connection was removed."})
        )
    else:
        row = await _own_connection(session, actor.customer_id, connection_id)
        had_catalogs = bool(row.catalogs)
        row.removed, row.token_enc = True, ""
    await session.commit()
    if had_catalogs:
        await records.apply_company_catalogs(session, actor.customer_id)
    return await staff_settings(request, session)


class ApiImportIn(BaseModel):
    url: str = Field(default="", max_length=2000)
    text: str = Field(default="", max_length=api_import.MAX_DOC_BYTES)
    tags: list[str] = Field(default_factory=list, max_length=500)
    paths: list[str] = Field(default_factory=list, max_length=500)


@router.post("/staff/company-api/import")
async def staff_company_api_import(
    body: ApiImportIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Settings proposed from API docs. Nothing is saved: the admin applies them through the settings endpoint."""
    actor, _user = await _ready(request, session, "admin")
    if not actor.platform_admin:
        raise HTTPException(status_code=403, detail="Platform admin role is required.")
    url, text = body.url.strip(), body.text.strip()
    if bool(url) == bool(text):
        raise HTTPException(status_code=400, detail="Give a URL, or a file or pasted text.")
    try:
        if url:
            text = await api_import.fetch_docs(url)
        if not text.strip():
            raise api_import.ImportRejected("No text was found.")
        spec = api_import.load_spec(text)
        if spec is not None:
            endpoints = api_import.outline(api_import.operations(spec))
            if not endpoints:
                raise api_import.ImportRejected("The document has no endpoints.")
            proposal, warnings = None, []
            if body.tags or body.paths:
                proposal, warnings = api_import.propose(spec, body.tags, body.paths, url)
            return {"kind": "openapi", "limit": api_import.MAX_ENDPOINTS, "endpoints": endpoints, "proposal": proposal, "warnings": warnings}
        try:
            proposal, warnings = await api_import.ask_helper(
                request.app.state.gemini, request.app.state.settings.gemini_summary_model, text
            )
        except api_import.ImportRejected:
            raise
        except GeminiNotConfigured as error:
            raise HTTPException(status_code=503, detail="The setup helper is not configured.") from error
        except Exception as error:
            logger.warning("API import helper failed: %s", type(error).__name__)
            raise HTTPException(status_code=502, detail="The setup helper could not be reached. Try again.") from error
    except api_import.ImportRejected as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return {"kind": "ai", "limit": api_import.MAX_ENDPOINTS, "endpoints": [], "proposal": proposal,
            "warnings": [localized(request, item) for item in warnings]}


class ApiTestIn(BaseModel):
    path: str = Field(default="", max_length=500)  # for a GraphQL connection, query is used instead
    query: str = Field(default="", max_length=20000)
    connection: str = Field(default="", max_length=36)  # an additional connection's id; empty is the first


@router.get("/staff/company-api/templates")
async def staff_company_api_templates(request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    await _ready(request, session, "admin")
    return TEMPLATES


def _test_failure(answer: dict, secret: str) -> str:
    """The status and the API's own message, such as "404 — Pet not found". The rest of the body stays private."""
    error = str(answer["error"])
    try:
        body = json.loads(answer.get("body") or "")
    except ValueError:
        body = None
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        body = body["error"]
    if isinstance(body, dict):
        for key in ("message", "error_description", "detail", "error", "title"):
            text = body.get(key)
            if isinstance(text, str) and text.strip():
                text = text.replace(secret, "***") if secret else text
                status = error.removeprefix("Company API returned ")
                return f"{status} — {text.strip()}"[:200]
    return error[:200]


@router.post("/staff/company-api/test")
async def staff_company_api_test(
    body: ApiTestIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """One GET on an allowed path with the company's saved settings. Only whether it worked comes back."""
    actor, _user = await _ready(request, session, "admin")
    if not actor.customer_id:
        raise HTTPException(status_code=400, detail="Choose a company.")
    company = await load_company(session, request.app.state.settings, actor.customer_id)
    bound = overlay(request.app.state.settings, company)
    if body.connection and body.connection != PRIMARY:
        found = next((item for item in company.company_api_connections if item.id == body.connection), None)
        if found is None:
            raise HTTPException(status_code=404, detail="Connection not found.")
        bound = connection_settings(request.app.state.settings, found)
    if body.connection and body.connection != PRIMARY and found.kind == "sql":
        return await _test_sql(request, found, body.query)
    if body.connection and body.connection != PRIMARY and found.kind == "graphql":
        return await _test_graphql(request, found, bound, body.query)
    path, _, query = body.path.strip().partition("?")
    scope = SimpleNamespace(permissions=SimpleNamespace(company_api_paths=[]), settings=bound)
    if not path.startswith("/") or "#" in query or unclear_path(path) or not path_allowed(scope, path):
        raise HTTPException(status_code=400, detail="Choose a path under one of the allowed paths.")
    mode = bound.company_api_mode.strip().lower()
    try:
        # As params, not in the URL: query-style auth adds its own params, which would replace a query in the URL.
        params = {key: values if len(values) > 1 else values[0] for key, values in parse_qs(query, keep_blank_values=True).items()}
        call = get_company_api(bound).request("GET", path, **({"params": params} if params else {}))
        answer = await asyncio.wait_for(call, timeout=bound.tool_timeout_seconds)
    except Exception as exc:
        unreached = f"The company API could not be reached ({type(exc).__name__})."
        return {"ok": False, "mode": mode, "detail": localized(request, unreached)}
    failed = isinstance(answer, dict) and "error" in answer
    detail = _test_failure(answer, bound.company_api_token) if failed else ""
    return {"ok": not failed, "mode": mode, "detail": localized(request, detail)}


@router.post("/staff/settings/embed-secret")
async def staff_rotate_embed(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    actor, _user = await _ready(request, session, "admin")
    from app.security.crypto import encrypt_text
    import secrets

    config = await session.get(CustomerConfig, actor.customer_id)
    if config is None:
        config = CustomerConfig(customer_id=actor.customer_id)
        session.add(config)
    secret = secrets.token_urlsafe(32)
    config.embed_secret_enc = encrypt_text(request.app.state.settings, secret)
    await session.commit()
    return {
        "embed_secret": secret,
        "note": "Sign base64url(JSON) with HMAC-SHA256. Fields: company_id, email, user_id, exp. exp is at most 15 minutes ahead.",
    }


def _hosts(values: list[str]) -> list[str]:
    cleaned = []
    for value in values:
        host = value.strip().lower().split("://")[-1].split("/")[0].split(":")[0]
        if host and host not in cleaned:
            cleaned.append(host)
    return cleaned


async def _test_graphql(request: Request, found: Any, bound: Any, query: str) -> dict:
    """One allow-listed query with the saved settings. A mutation is never run from here."""
    from app.connectors import graphql

    try:
        operation = graphql.check(found, query)
        if operation.kind != "query":
            raise graphql.Refused("Only a query can be tried here.")
    except graphql.Refused as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    try:
        answer = await asyncio.wait_for(graphql.execute(bound, query, None), timeout=bound.tool_timeout_seconds)
    except Exception as exc:
        unreached = f"The company API could not be reached ({type(exc).__name__})."
        return {"ok": False, "mode": "live", "detail": localized(request, unreached)}
    failed = "error" in answer
    detail = _test_failure(answer, bound.company_api_token) if failed else ""
    return {"ok": not failed, "mode": "live", "detail": localized(request, detail)}


async def _test_sql(request: Request, found: Any, sql: str) -> dict:
    """One allowed SELECT with the saved URL. Only whether it worked comes back."""
    answer = await sql_db.run(found, sql)
    detail = str(answer.get("error") or "")
    return {"ok": not detail, "mode": "live", "detail": localized(request, detail)}
