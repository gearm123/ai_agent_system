"""Create and edit the public chat widgets a company places on its site."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Customer, User, Widget, new_id, utcnow
from app.db.repositories import customer_agent_names
from app.deps import get_session, identify
from app.widgets import (
    frame_ancestors,
    new_identity_secret,
    new_public_key,
    normalize_origin,
    seal_secret,
)

DisplayMode = Literal["bubble", "panel", "inline"]
HandoffMode = Literal["team", "notify"]

router = APIRouter(prefix="/widgets", dependencies=[Depends(identify)])

DEFAULT_BRANDING = {
    "name": "",
    "logo": "",
    "position": "right",
    "colors": {"primary": "#1f6b4a", "background": "#f6f4ef", "text": "#1c2430"},
}


class WidgetIn(BaseModel):
    company_id: str = Field(min_length=1)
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


def _branding(value: dict | None) -> dict:
    merged = {
        "name": "",
        "logo": "",
        "position": "right",
        "colors": dict(DEFAULT_BRANDING["colors"]),
    }
    incoming = value or {}
    if incoming.get("name"):
        merged["name"] = str(incoming["name"])[:200]
    if incoming.get("logo"):
        merged["logo"] = str(incoming["logo"])[:500]
    position = str(incoming.get("position") or "right")
    merged["position"] = "left" if position == "left" else "right"
    colors = incoming.get("colors") if isinstance(incoming.get("colors"), dict) else {}
    for key in ("primary", "background", "text"):
        if colors.get(key):
            merged["colors"][key] = str(colors[key])[:32]
    return merged


def _origins(values: list[str]) -> list[str]:
    cleaned = []
    for value in values:
        origin = normalize_origin(value)
        if not origin:
            continue
        if "://" not in origin or any(character in origin for character in " ;\"'"):
            raise HTTPException(status_code=400, detail="Each origin needs a scheme, such as https://example.com.")
        if origin not in cleaned:
            cleaned.append(origin)
    return cleaned


def _public(row: Widget, *, secret: str | None = None) -> dict:
    body = {
        "id": row.id,
        "company_id": row.company_id,
        "public_key": row.public_key,
        "agent_name": row.agent_name,
        "allowed_origins": list(row.allowed_origins or []),
        "branding": row.branding or {},
        "greeting": row.greeting,
        "language": row.language,
        "allow_guests": row.allow_guests,
        "customer_signin": row.customer_signin,
        "display_mode": row.display_mode,
        "auto_open": row.auto_open,
        "auto_open_delay": row.auto_open_delay,
        "teaser_text": row.teaser_text,
        "launcher_label": row.launcher_label,
        "handoff_mode": row.handoff_mode,
        "handoff_email": row.handoff_email,
        "handoff_whatsapp": row.handoff_whatsapp,
        "active": row.active,
        "identity_secret_set": bool(row.identity_secret_enc),
        "hosted_path": f"/c/{row.public_key}",
        "embed_path": f"/c/{row.public_key}?mode=embed",
        "frame_ancestors": frame_ancestors(row.allowed_origins or []),
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }
    if secret:
        body["identity_secret"] = secret
        body["identity_token"] = {
            "alg": "HS256",
            "fields": ["customer_id", "name", "email", "exp"],
            "note": "Sign base64url(JSON) with HMAC-SHA256 and join body.signature. exp is a unix time at most 15 minutes ahead.",
        }
    return body


async def _admin(request: Request, session: AsyncSession, company_id: str) -> None:
    actor = request.state.actor
    if actor.admin or getattr(actor, "platform_admin", False):
        return
    if actor.customer_id != company_id:
        raise HTTPException(status_code=403, detail="This key belongs to another company.")
    user = await session.get(User, actor.user_id)
    if user is None or user.customer_id != company_id or user.role != "admin":
        raise HTTPException(status_code=403, detail="Company admin role is required.")


async def _require_agent(session: AsyncSession, company_id: str, agent_name: str) -> None:
    enabled = await customer_agent_names(session, company_id)
    if enabled is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    if agent_name not in enabled:
        raise HTTPException(status_code=400, detail="This company does not have this agent.")


@router.post("")
async def create_widget(
    body: WidgetIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    await _admin(request, session, body.company_id.strip())
    if await session.get(Customer, body.company_id.strip()) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    await _require_agent(session, body.company_id.strip(), body.agent_name.strip())
    secret = new_identity_secret()
    row = Widget(
        id=new_id(),
        company_id=body.company_id.strip(),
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
    return _public(row, secret=secret)


@router.get("")
async def list_widgets(
    request: Request,
    company_id: str = Query(min_length=1),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    await _admin(request, session, company_id)
    result = await session.execute(select(Widget).where(Widget.company_id == company_id))
    return [_public(row) for row in result.scalars().all()]


@router.get("/{widget_id}")
async def get_widget(
    widget_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    row = await session.get(Widget, widget_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Widget not found.")
    await _admin(request, session, row.company_id)
    return _public(row)


@router.patch("/{widget_id}")
async def patch_widget(
    widget_id: str,
    body: WidgetPatch,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    row = await session.get(Widget, widget_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Widget not found.")
    await _admin(request, session, row.company_id)
    secret = None
    if body.agent_name is not None:
        await _require_agent(session, row.company_id, body.agent_name.strip())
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
    return _public(row, secret=secret)
