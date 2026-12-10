"""The platform admin's customer setup page: the list, a company's basics, its purposes, website and uploads.

Everything else on the page uses the ordinary staff endpoints on the selected company. Platform admins only.
"""

from __future__ import annotations

import re
from datetime import timezone
from typing import Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.api_connections import load_connections
from app.api.connect_link import link_state, set_link
from app.config import get_settings
from app.core import sync_cost, usage_limit
from app.core.run_log import SELECTABLE_MODELS, model_choices
from app.core.monitoring import company_monitoring, empty
from app.db.models import (
    Customer,
    CustomerAgent,
    CustomerConfig,
    CustomerConnection,
    SourceSync,
    StaffLoginToken,
    MetaPage,
    TelegramBot,
    WhatsAppNumber,
    UploadedItem,
    User,
    UserSource,
    Widget,
    utcnow,
)
from app.db.repositories import enable_customer_sources, save_customer
from app.deps import get_session, identify, require_actor
from app.knowledge.trigger import request_sync
from app.companies.keys import hash_key
from app.staff.access import ensure_admin_approval_policy
from app.staff.login import invite_token
from app.staff.sessions import request_is_https
from scripts.seed_demo_company import COMPANY_ID as DEMO_COMPANY_ID, seed_company

router = APIRouter(prefix="/staff/onboarding", dependencies=[Depends(identify)])

# What a customer uses the product for, and the agent that does it.
PURPOSE_AGENTS = {"website": "website-assistant", "admin": "admin-assistant", "internal": "office-assistant"}
EMBEDDED_AGENT = PURPOSE_AGENTS["admin"]
# Chat apps have no agent of their own: they use a widget's.
CHANNEL_PURPOSES = {
    "telegram": (TelegramBot, "Disconnect the Telegram bot first."),
    "whatsapp": (WhatsAppNumber, "Disconnect the WhatsApp number first."),
    "meta": (MetaPage, "Disconnect the Facebook Page first."),
}


class BasicsIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    business_type: str = Field(default="", max_length=40)  # the starter texts live in the staff app
    extra_instructions: str = Field(default="", max_length=4000)


class PurposesIn(BaseModel):
    purposes: list[Literal["website", "admin", "internal", "telegram", "whatsapp", "meta"]]


class WebsiteIn(BaseModel):
    url: str = Field(min_length=3, max_length=500)


def _origin(request: Request) -> str:
    scheme = "https" if request_is_https(request) else request.url.scheme
    return f"{scheme}://{request.url.netloc}"


def _platform_admin(request: Request) -> None:
    if not require_actor(request.state.actor).platform_admin:
        raise HTTPException(status_code=403, detail="Platform admin role is required.")


def website_url(raw: str) -> str:
    site = raw.strip()
    if "://" not in site:
        site = "https://" + site
    parsed = urlparse(site)
    if parsed.scheme not in {"http", "https"} or "." not in parsed.netloc or any(ch.isspace() for ch in site):
        raise HTTPException(status_code=400, detail="Enter a valid website URL.")
    return site


async def new_company_id(session: AsyncSession, name: str) -> str:
    """A free id made from the name."""
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "company"
    company_id, number = base, 1
    while await session.get(Customer, company_id) is not None:
        number += 1
        company_id = f"{base}-{number}"
    return company_id


async def _company(session: AsyncSession, company_id: str) -> tuple[Customer, CustomerConfig]:
    company = await session.get(Customer, company_id)
    if company is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    config = await session.get(CustomerConfig, company_id)
    if config is None:
        config = CustomerConfig(customer_id=company_id)
        session.add(config)
        await session.flush()
    return company, config


async def _agents(session: AsyncSession, company_id: str) -> set[str]:
    query = select(CustomerAgent.agent_name).where(CustomerAgent.customer_id == company_id)
    return set((await session.execute(query)).scalars())


async def _state(session: AsyncSession, company_id: str) -> dict:
    """The company's basics and what is configured. No secrets."""
    company = await session.get(Customer, company_id)
    if company is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    config = await session.get(CustomerConfig, company_id)
    enabled = await _agents(session, company_id)
    sync = await session.get(SourceSync, (company_id, "website"))
    google = await session.get(CustomerConnection, (company_id, "google"))
    microsoft = await session.get(CustomerConnection, (company_id, "microsoft"))

    async def count(model, column) -> int:
        return await session.scalar(select(func.count()).select_from(model).where(column == company_id)) or 0

    connected = bool(google and google.refresh_token and google.status != "needs_reconnect")
    microsoft_connected = bool(microsoft and microsoft.refresh_token and microsoft.status != "needs_reconnect")
    files = await session.get(SourceSync, (company_id, "onedrive"))
    files_status = "not_set_up" if not microsoft_connected else (files.status if files else "idle")
    purposes = [purpose for purpose, agent in PURPOSE_AGENTS.items() if agent in enabled]
    for purpose, (model, _refusal) in CHANNEL_PURPOSES.items():
        if ((config.onboarding if config else None) or {}).get(purpose) or await count(model, model.company_id):
            purposes.append(purpose)
    return {
        "company_id": company_id,
        "name": company.name,
        "description": (config.description if config else "") or "",
        "business_type": ((config.onboarding if config else None) or {}).get("business_type", ""),
        "extra_instructions": (config.extra_instructions if config else "") or "",
        "website_url": (config.website_url if config else "") or "",
        "purposes": purposes,
        "website_synced": bool(sync and sync.status in {"ok", "ready"}),
        "widgets": await count(Widget, Widget.company_id),
        "api": bool(config and config.company_api_base_url) or bool(await load_connections(session, None, company_id)),
        "google": connected,
        "google_email": (google.account_email or "") if connected else "",
        "google_connected_at": google.updated_at.isoformat() if connected else "",
        "onedrive": {
            "status": files_status,
            "items": files.items if files else 0,
            "processed": files.processed if files else 0,
            "failed": files.failed if files else 0,
            "error": (files.error or "") if files and microsoft_connected else "",
        },
        "microsoft": microsoft_connected,
        "microsoft_email": (microsoft.account_email or "") if microsoft_connected else "",
        "microsoft_connected_at": microsoft.updated_at.isoformat() if microsoft_connected else "",
        "uploads": await count(UploadedItem, UploadedItem.customer_id),
        "users": await count(User, User.customer_id),
        "model": company.ai_model,
        "models": model_choices(),
        "usage": (await usage_limit.current_usage(session, get_settings(), company)).as_dict(),
        "sync_cost_ils": await _sync_cost_ils(session, company_id),
    }


async def _sync_cost_ils(session: AsyncSession, company_id: str) -> float:
    """This month's syncing and indexing cost. Shown beside the usage, never counted in it."""
    _month, start, end = usage_limit.month_window()
    usd = await sync_cost.month_cost_usd(session, company_id, start, end)
    return round(usd * get_settings().ils_per_usd, 2)


def _apply_basics(company: Customer, config: CustomerConfig, body: BasicsIn) -> None:
    company.name = body.name.strip()
    config.description = body.description.strip()
    config.extra_instructions = body.extra_instructions.strip()
    config.onboarding = {**(config.onboarding or {}), "business_type": body.business_type}


def _named(body: BasicsIn) -> str:
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Enter the company name.")
    return name


@router.get("")
async def list_companies(request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    _platform_admin(request)
    ids = (await session.execute(select(Customer.id).order_by(Customer.name, Customer.id))).scalars().all()
    numbers = await company_monitoring(session)
    return [{**await _state(session, company_id), "monitoring": numbers.get(company_id, empty())} for company_id in ids]


@router.post("")
async def create_company(body: BasicsIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """A new company with nothing enabled until its purposes are chosen."""
    _platform_admin(request)
    name = _named(body)
    company_id = await new_company_id(session, name)
    await save_customer(session, customer_id=company_id, name=name, agents=[], sources=[])
    _apply_basics(*await _company(session, company_id), body)
    await session.commit()
    return await _state(session, company_id)


@router.post("/demo")
async def reset_demo_company(request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """Create the sales demo company, or put its settings back. Safe to repeat."""
    _platform_admin(request)
    await seed_company(session, request.app.state.gemini)
    return await _state(session, DEMO_COMPANY_ID)


@router.get("/{company_id}")
async def read_company(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    return await _state(session, company_id)


@router.patch("/{company_id}")
async def save_basics(
    company_id: str, body: BasicsIn, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    _platform_admin(request)
    company, config = await _company(session, company_id)
    _named(body)
    _apply_basics(company, config, body)
    await session.commit()
    return await _state(session, company_id)


class ModelIn(BaseModel):
    model: str = Field(max_length=80)


@router.put("/{company_id}/model")
async def save_model(
    company_id: str, body: ModelIn, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    """The model all of the company's agents use, from the next run. Only priced, selectable models."""
    _platform_admin(request)
    company, _config = await _company(session, company_id)
    if body.model not in SELECTABLE_MODELS:
        raise HTTPException(status_code=400, detail="Choose one of the listed models.")
    company.ai_model = body.model
    await session.commit()
    return await _state(session, company_id)


class UsageLimitIn(BaseModel):
    monthly_limit_ils: float | None = Field(default=None, ge=0, le=10_000_000)  # empty: no limit
    topup_ils: float | None = Field(default=None, ge=0, le=10_000_000)  # for this month only


@router.put("/{company_id}/usage-limit")
async def save_usage_limit(
    company_id: str, body: UsageLimitIn, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    """The company's monthly AI usage limit and this month's top-up, in shekels."""
    _platform_admin(request)
    company, _config = await _company(session, company_id)
    await usage_limit.set_limits(
        session, request.app.state.settings, company, limit=body.monthly_limit_ils, topup=body.topup_ils
    )
    return await _state(session, company_id)


@router.put("/{company_id}/purposes")
async def save_purposes(
    company_id: str, body: PurposesIn, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    """Enable the chosen purposes' agents and disable the others. Settings are kept either way."""
    _platform_admin(request)
    _company_row, config = await _company(session, company_id)
    enabled = await _agents(session, company_id)
    for purpose, (model, refusal) in CHANNEL_PURPOSES.items():
        if purpose not in body.purposes and await session.scalar(select(model.id).where(model.company_id == company_id)):
            raise HTTPException(status_code=400, detail=refusal)
    config.onboarding = {**(config.onboarding or {}), **{purpose: purpose in body.purposes for purpose in CHANNEL_PURPOSES}}
    wanted = {PURPOSE_AGENTS[purpose] for purpose in body.purposes if purpose in PURPOSE_AGENTS}
    for agent in PURPOSE_AGENTS.values():
        if agent in wanted and agent not in enabled:
            session.add(CustomerAgent(customer_id=company_id, agent_name=agent))
        elif agent not in wanted and agent in enabled:
            await session.execute(
                delete(CustomerAgent).where(CustomerAgent.customer_id == company_id, CustomerAgent.agent_name == agent)
            )
    if EMBEDDED_AGENT in wanted and (EMBEDDED_AGENT not in enabled or not config.embed_agent):
        config.embed_agent = EMBEDDED_AGENT
    elif EMBEDDED_AGENT not in wanted and config.embed_agent == EMBEDDED_AGENT:
        config.embed_agent = ""  # the settings page only accepts an enabled agent
    await ensure_admin_approval_policy(session, company_id)
    await session.commit()
    return await _state(session, company_id)


async def _read_link(request: Request, session: AsyncSession, company_id: str, platform: str) -> dict:
    _platform_admin(request)
    await _company(session, company_id)
    return link_state(request.app.state.settings, await session.get(CustomerConfig, company_id), platform)


async def _make_link(request: Request, session: AsyncSession, company_id: str, platform: str) -> dict:
    """The company's current connect link, or a new one that lasts a week."""
    _platform_admin(request)
    settings = request.app.state.settings
    configured = settings.google_oauth_configured if platform == "google" else settings.microsoft_oauth_configured
    if not configured:
        raise HTTPException(status_code=400, detail=f"{platform.capitalize()} OAuth is not configured on this server.")
    if not settings.api_key:
        raise HTTPException(status_code=400, detail="Set API_KEY before making a connect link.")
    _company_row, config = await _company(session, company_id)
    set_link(config, keep=True, platform=platform)
    await session.commit()
    return link_state(settings, config, platform)


async def _revoke_link(request: Request, session: AsyncSession, company_id: str, platform: str) -> dict:
    _platform_admin(request)
    _company_row, config = await _company(session, company_id)
    set_link(config, keep=False, platform=platform)
    await session.commit()
    return link_state(request.app.state.settings, config, platform)


@router.get("/{company_id}/google-link")
async def read_google_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _read_link(request, session, company_id, "google")


@router.post("/{company_id}/google-link")
async def make_google_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _make_link(request, session, company_id, "google")


@router.delete("/{company_id}/google-link")
async def revoke_google_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _revoke_link(request, session, company_id, "google")


class FacebookLinkIn(BaseModel):
    widget_id: str = Field(min_length=1)  # the agent and handoff rules the connected Page will use


@router.get("/{company_id}/facebook-link")
async def read_facebook_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _read_link(request, session, company_id, "facebook")


@router.post("/{company_id}/facebook-link")
async def make_facebook_link(
    company_id: str, body: FacebookLinkIn, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    _platform_admin(request)
    settings = request.app.state.settings
    if not settings.meta_app_configured:
        raise HTTPException(status_code=400, detail="The platform Meta app is not configured on this server.")
    if not settings.api_key:
        raise HTTPException(status_code=400, detail="Set API_KEY before making a connect link.")
    _company_row, config = await _company(session, company_id)
    widget = await session.get(Widget, body.widget_id)
    if widget is None or widget.company_id != company_id:
        raise HTTPException(status_code=404, detail="Widget not found.")
    if await session.scalar(select(MetaPage.id).where(MetaPage.company_id == company_id)):
        raise HTTPException(status_code=409, detail="Disconnect the Facebook Page first.")
    set_link(config, keep=True, platform="facebook")
    link = config.onboarding["facebook_link"]
    config.onboarding = {**config.onboarding, "facebook_link": {**link, "widget_id": widget.id}}
    await session.commit()
    return link_state(settings, config, "facebook")


@router.delete("/{company_id}/facebook-link")
async def revoke_facebook_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _revoke_link(request, session, company_id, "facebook")


@router.get("/{company_id}/whatsapp-link")
async def read_whatsapp_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _read_link(request, session, company_id, "whatsapp")


@router.post("/{company_id}/whatsapp-link")
async def make_whatsapp_link(
    company_id: str, body: FacebookLinkIn, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    _platform_admin(request)
    settings = request.app.state.settings
    if not settings.wa_signup_configured:
        raise HTTPException(status_code=400, detail="WhatsApp signup is not configured on this server.")
    if not settings.api_key:
        raise HTTPException(status_code=400, detail="Set API_KEY before making a connect link.")
    _company_row, config = await _company(session, company_id)
    widget = await session.get(Widget, body.widget_id)
    if widget is None or widget.company_id != company_id:
        raise HTTPException(status_code=404, detail="Widget not found.")
    if await session.scalar(select(WhatsAppNumber.id).where(WhatsAppNumber.company_id == company_id)):
        raise HTTPException(status_code=409, detail="Disconnect the WhatsApp number first.")
    set_link(config, keep=True, platform="whatsapp")
    link = config.onboarding["whatsapp_link"]
    config.onboarding = {**config.onboarding, "whatsapp_link": {**link, "widget_id": widget.id}}
    await session.commit()
    return link_state(settings, config, "whatsapp")


@router.delete("/{company_id}/whatsapp-link")
async def revoke_whatsapp_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _revoke_link(request, session, company_id, "whatsapp")


@router.get("/{company_id}/microsoft-link")
async def read_microsoft_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _read_link(request, session, company_id, "microsoft")


@router.post("/{company_id}/microsoft-link")
async def make_microsoft_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _make_link(request, session, company_id, "microsoft")


@router.delete("/{company_id}/microsoft-link")
async def revoke_microsoft_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    return await _revoke_link(request, session, company_id, "microsoft")


@router.get("/{company_id}/invites")
async def list_invites(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    """Invites nobody has used or revoked, newest first."""
    _platform_admin(request)
    await _company(session, company_id)
    secret = request.app.state.settings.api_key
    query = (
        select(StaffLoginToken, User)
        .join(User, User.id == StaffLoginToken.user_id)
        .where(
            StaffLoginToken.purpose == "invite", StaffLoginToken.used_at.is_(None),
            StaffLoginToken.customer_id == company_id, User.customer_id == company_id, User.active.is_(False),
        )
        .order_by(StaffLoginToken.created_at.desc())
    )
    rows = []
    for token, user in await session.execute(query):
        expires = token.expires_at if token.expires_at.tzinfo else token.expires_at.replace(tzinfo=timezone.utc)
        expired = expires < utcnow()
        raw = invite_token(secret, token.id) if secret else ""
        usable = bool(raw) and not expired and hash_key(raw) == token.token_hash  # older invites can't be rebuilt
        rows.append({
            "id": token.id, "email": token.email, "role": user.role, "expired": expired,
            "link": f"{_origin(request)}/app/sign-in?token={raw}" if usable else "",
        })
    return rows


@router.delete("/{company_id}/invites/{invite_id}")
async def revoke_invite(
    company_id: str, invite_id: str, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    """The link stops working, and the person who never joined is removed so they can be invited again."""
    _platform_admin(request)
    token = await session.get(StaffLoginToken, invite_id)
    if token is None or token.customer_id != company_id or token.purpose != "invite" or token.used_at is not None:
        raise HTTPException(status_code=404, detail="Invite not found.")
    user = await session.get(User, token.user_id) if token.user_id else None
    await session.delete(token)
    if user is not None and user.customer_id == company_id and not user.active:
        await session.execute(delete(StaffLoginToken).where(StaffLoginToken.user_id == user.id))
        await session.execute(delete(UserSource).where(UserSource.user_id == user.id))
        await session.delete(user)
    await session.commit()
    return {"status": "revoked"}


@router.get("/{company_id}/uploads")
async def list_uploads(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    """The documents uploaded for this company, newest first. Names only."""
    _platform_admin(request)
    await _company(session, company_id)
    query = (
        select(UploadedItem.id, UploadedItem.name)
        .where(UploadedItem.customer_id == company_id)
        .order_by(UploadedItem.created_at.desc())
        .limit(100)
    )
    return [{"id": item_id, "name": name} for item_id, name in await session.execute(query)]


@router.post("/{company_id}/website")
async def add_website(
    company_id: str, body: WebsiteIn, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    """Save the website, turn on the website source and queue a sync."""
    _platform_admin(request)
    _company_row, config = await _company(session, company_id)
    config.website_url = website_url(body.url)
    await enable_customer_sources(session, company_id, ["website"])
    await request_sync(session, company_id, ["website"])
    return await _state(session, company_id)
