"""The platform admin's customer setup page: the list, a company's basics, its purposes, website and uploads.

Everything else on the page uses the ordinary staff endpoints on the selected company. Platform admins only.
"""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.connect_link import link_state, set_link
from app.core.monitoring import company_monitoring, empty
from app.db.models import (
    Customer,
    CustomerAgent,
    CustomerConfig,
    CustomerConnection,
    SourceSync,
    UploadedItem,
    User,
    Widget,
)
from app.db.repositories import enable_customer_sources, save_customer
from app.deps import get_session, identify, require_actor
from app.knowledge.trigger import request_sync
from app.staff.access import ensure_admin_approval_policy

router = APIRouter(prefix="/staff/onboarding", dependencies=[Depends(identify)])

# What a customer uses the product for, and the agent that does it.
PURPOSE_AGENTS = {"website": "website-assistant", "admin": "admin-assistant", "internal": "office-assistant"}
EMBEDDED_AGENT = PURPOSE_AGENTS["admin"]


class BasicsIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    business_type: str = Field(default="", max_length=40)  # the starter texts live in the staff app
    extra_instructions: str = Field(default="", max_length=4000)


class PurposesIn(BaseModel):
    purposes: list[Literal["website", "admin", "internal"]]


class WebsiteIn(BaseModel):
    url: str = Field(min_length=3, max_length=500)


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

    async def count(model, column) -> int:
        return await session.scalar(select(func.count()).select_from(model).where(column == company_id)) or 0

    connected = bool(google and google.refresh_token and google.status != "needs_reconnect")
    return {
        "company_id": company_id,
        "name": company.name,
        "description": (config.description if config else "") or "",
        "business_type": ((config.onboarding if config else None) or {}).get("business_type", ""),
        "extra_instructions": (config.extra_instructions if config else "") or "",
        "website_url": (config.website_url if config else "") or "",
        "purposes": [purpose for purpose, agent in PURPOSE_AGENTS.items() if agent in enabled],
        "website_synced": bool(sync and sync.status in {"ok", "ready"}),
        "widgets": await count(Widget, Widget.company_id),
        "api": bool(config and config.company_api_base_url),
        "google": connected,
        "google_email": (google.account_email or "") if connected else "",
        "google_connected_at": google.updated_at.isoformat() if connected else "",
        "uploads": await count(UploadedItem, UploadedItem.customer_id),
        "users": await count(User, User.customer_id),
    }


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


@router.put("/{company_id}/purposes")
async def save_purposes(
    company_id: str, body: PurposesIn, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    """Enable the chosen purposes' agents and disable the others. Settings are kept either way."""
    _platform_admin(request)
    _company_row, config = await _company(session, company_id)
    enabled = await _agents(session, company_id)
    wanted = {PURPOSE_AGENTS[purpose] for purpose in body.purposes}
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


@router.get("/{company_id}/google-link")
async def read_google_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    await _company(session, company_id)
    return link_state(request.app.state.settings, await session.get(CustomerConfig, company_id))


@router.post("/{company_id}/google-link")
async def make_google_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """The company's current connect link, or a new one that lasts a week."""
    _platform_admin(request)
    if not request.app.state.settings.google_oauth_configured:
        raise HTTPException(status_code=400, detail="Google OAuth is not configured on this server.")
    if not request.app.state.settings.api_key:
        raise HTTPException(status_code=400, detail="Set API_KEY before making a connect link.")
    _company_row, config = await _company(session, company_id)
    set_link(config, keep=True)
    await session.commit()
    return link_state(request.app.state.settings, config)


@router.delete("/{company_id}/google-link")
async def revoke_google_link(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    _company_row, config = await _company(session, company_id)
    set_link(config, keep=False)
    await session.commit()
    return link_state(request.app.state.settings, config)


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
