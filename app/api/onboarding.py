"""The onboarding wizard's own steps: create the company, add its website, and remember how far it got.

Everything else in the wizard uses the ordinary staff endpoints. Platform admins only.
"""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies import save_company_config
from app.db.models import Customer, CustomerConfig, UploadedItem
from app.db.repositories import enable_customer_sources, save_customer
from app.deps import get_session, identify, require_actor
from app.knowledge.trigger import request_sync

router = APIRouter(prefix="/staff/onboarding", dependencies=[Depends(identify)])

Language = Literal["en", "he"]
Step = Literal["website", "widget", "instructions", "sources", "staff", "summary", "done"]


class NewCompanyIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    languages: list[Language] = Field(min_length=1)


class ProgressIn(BaseModel):
    step: Step | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    languages: list[Language] | None = Field(default=None, min_length=1)
    website_skipped: bool | None = None
    business_type: str | None = Field(default=None, max_length=40)  # the starter texts live in the staff app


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


async def _state(session: AsyncSession, config: CustomerConfig) -> dict:
    company = await session.get(Customer, config.customer_id)
    progress = config.onboarding or {}
    return {
        "company_id": config.customer_id,
        "name": company.name if company else "",
        "description": config.description or "",
        "website_url": config.website_url or "",
        "step": progress.get("step", "website"),
        "languages": progress.get("languages") or ["en"],
        "website_skipped": bool(progress.get("website_skipped")),
        "business_type": progress.get("business_type", ""),
    }


async def _onboarded(session: AsyncSession, company_id: str) -> CustomerConfig:
    config = await session.get(CustomerConfig, company_id)
    if config is None or not config.onboarding:
        raise HTTPException(status_code=404, detail="This company is not being onboarded.")
    return config


@router.get("")
async def list_onboarding(request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    _platform_admin(request)
    query = select(CustomerConfig).order_by(CustomerConfig.customer_id)
    return [await _state(session, row) for row in (await session.execute(query)).scalars() if row.onboarding]


@router.post("")
async def start_onboarding(body: NewCompanyIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Enter the company name.")
    company_id = await new_company_id(session, name)
    try:
        await save_customer(session, customer_id=company_id, name=name, agents=["website-assistant"], sources=[])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    config = await save_company_config(
        session,
        request.app.state.settings,
        company_id,
        {"description": body.description.strip(), "onboarding": {"step": "website", "languages": list(body.languages)}},
        {},
    )
    return await _state(session, config)


@router.patch("/{company_id}")
async def save_progress(
    company_id: str, body: ProgressIn, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    _platform_admin(request)
    config = await _onboarded(session, company_id)
    changes = body.model_dump(exclude_none=True)
    name = changes.pop("name", None)
    if name is not None:
        if not name.strip():
            raise HTTPException(status_code=400, detail="Enter the company name.")
        (await session.get(Customer, company_id)).name = name.strip()
    description = changes.pop("description", None)
    if description is not None:
        config.description = description.strip()
    config.onboarding = {**config.onboarding, **changes}
    await session.commit()
    return await _state(session, config)


@router.get("/{company_id}/uploads")
async def list_uploads(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    """The documents uploaded for this company, newest first. Names only."""
    _platform_admin(request)
    await _onboarded(session, company_id)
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
    config = await _onboarded(session, company_id)
    config.website_url = website_url(body.url)
    config.onboarding = {**config.onboarding, "website_skipped": False}
    await enable_customer_sources(session, company_id, ["website"])
    await request_sync(session, company_id, ["website"])
    return await _state(session, config)
