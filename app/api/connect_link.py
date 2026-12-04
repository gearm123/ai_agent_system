"""The link a customer opens to connect their own Google account, without signing in to the staff app.

The URL is signed, names one company, expires, and works only while its id is the one stored for that
company. Making the link, and the platform admin checks around it, keep our own accounts off a customer.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timezone
from html import escape

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies import seal_token
from app.db.models import Customer, CustomerConfig, User
from app.db.repositories import enable_customer_sources, save_connection
from app.deps import get_session
from app.oauth.flow import GOOGLE, PLATFORM_SOURCES, consent_url, exchange_code, sign_state
from app.staff.access import is_member
from app.staff.sessions import SESSION_COOKIE, session_from_token

router = APIRouter()
LINK_DAYS = 7
_KEY = "google_link"  # in CustomerConfig.onboarding

TEXT = {
    "title": ("Connect your Google account", "חיבור חשבון Google"),
    "explain": (
        "This connects Drive and Gmail for {name}. Sign in with the account that belongs to {name}.",
        "החיבור מאפשר גישה ל-Drive ול-Gmail עבור {name}. התחברו עם החשבון ששייך ל-{name}.",
    ),
    "go": ("Continue with Google", "המשך עם Google"),
    "done": ("Connected, thank you", "החיבור בוצע, תודה"),
    "close": ("You can close this page.", "אפשר לסגור את הדף."),
    "invalid": (
        "This link is not valid any more. Ask for a new one.",
        "הקישור אינו תקף עוד. בקשו קישור חדש.",
    ),
    "admin": (
        "You are signed in as a platform admin. Send this link to the customer; do not use it yourself.",
        "אתם מחוברים כמנהלי הפלטפורמה. שלחו את הקישור ללקוח; אל תשתמשו בו בעצמכם.",
    ),
    "ours": (
        "This Google account belongs to a platform admin, so it was not connected. Sign in with the customer's account.",
        "חשבון Google הזה שייך למנהל הפלטפורמה ולכן לא חובר. התחברו עם החשבון של הלקוח.",
    ),
    "failed": ("Google was not connected. Open the link again to retry.", "Google לא חובר. פתחו שוב את הקישור כדי לנסות."),
}


def _sign(secret: str, body: str) -> str:
    return hmac.new(secret.encode(), f"google-link:{body}".encode(), hashlib.sha256).hexdigest()


def _token(secret: str, company_id: str, link: dict) -> str:
    raw = json.dumps([company_id, link["id"], link["exp"]], separators=(",", ":")).encode().hex()
    return f"{raw}.{_sign(secret, raw)}"


def _stored(config: CustomerConfig | None) -> dict | None:
    """The company's link, while it has not expired or been revoked."""
    link = ((config.onboarding if config else None) or {}).get(_KEY)
    return link if link and link["exp"] > time.time() else None


async def read_link(session: AsyncSession, secret: str, token: str) -> tuple[str, str] | None:
    """The company and link id of a token that is signed by us, current and not revoked."""
    raw, _, digest = token.partition(".")
    if not secret or not hmac.compare_digest(_sign(secret, raw).encode(), digest.encode()):
        return None
    company_id, link_id, expires = json.loads(bytes.fromhex(raw))
    link = _stored(await session.get(CustomerConfig, company_id))
    if expires <= time.time() or link is None or link["id"] != link_id:
        return None
    return company_id, link_id


def link_state(settings, config: CustomerConfig | None) -> dict:
    link = _stored(config)
    if link is None or not settings.api_key:
        return {"url": "", "expires_at": ""}
    base = (settings.public_base_url or "http://127.0.0.1:8000").rstrip("/")
    return {
        "url": f"{base}/connect/google/{_token(settings.api_key, config.customer_id, link)}",
        "expires_at": datetime.fromtimestamp(link["exp"], timezone.utc).isoformat(),
    }


def set_link(config: CustomerConfig, keep: bool) -> None:
    """Keep the current link or make one; keep=False revokes."""
    data = dict(config.onboarding or {})
    if not keep:
        data.pop(_KEY, None)
    elif _stored(config) is None:
        data[_KEY] = {"id": secrets.token_urlsafe(18), "exp": int(time.time()) + LINK_DAYS * 86400}
    config.onboarding = data


def _page(request: Request, key: str, name: str = "", go: str = "", status: int = 200) -> HTMLResponse:
    hebrew = request.headers.get("accept-language", "").strip().lower().startswith("he")
    at = 1 if hebrew else 0

    def say(item: str) -> str:
        return escape(TEXT[item][at].format(name=name))

    if key == "explain":
        body = f'<h1>{say("title")}</h1><p>{say("explain")}</p><p><a href="{escape(go)}">{say("go")}</a></p>'
    elif key == "done":
        body = f'<h1>{say("done")}</h1><p>{say("close")}</p>'
    else:
        body = f"<p>{say(key)}</p>"
    return HTMLResponse(
        f'<!doctype html><html lang="{"he" if hebrew else "en"}" dir="{"rtl" if hebrew else "ltr"}"><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{say("title")}</title>'
        '<body style="font-family:sans-serif;max-width:32rem;margin:4rem auto;padding:0 1rem;line-height:1.6">'
        f"{body}</body></html>",
        status_code=status,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


async def _platform_browser(request: Request, session: AsyncSession, company_id: str) -> bool:
    """Signed in here as a platform admin who is not a member of this company."""
    staff = await session_from_token(session, request.cookies.get(SESSION_COOKIE))
    if staff is None or not staff.platform_admin:
        return False
    user = await session.get(User, staff.user_id)
    return not await is_member(session, company_id, user.email if user else None)


@router.get("/connect/google/{token}")
async def open_link(token: str, request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    found = await read_link(session, request.app.state.settings.api_key, token)
    if found is None:
        return _page(request, "invalid", status=410)
    if await _platform_browser(request, session, found[0]):
        return _page(request, "admin", status=403)
    company = await session.get(Customer, found[0])
    return _page(request, "explain", name=company.name, go=f"{token}/go")


@router.get("/connect/google/{token}/go")
async def start_consent(token: str, request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    settings = request.app.state.settings
    found = await read_link(session, settings.api_key, token)
    if found is None:
        return _page(request, "invalid", status=410)
    if await _platform_browser(request, session, found[0]):
        return _page(request, "admin", status=403)
    sources = list(PLATFORM_SOURCES[GOOGLE])
    state = sign_state(settings.api_key, customer_id=found[0], platform=GOOGLE, sources=sources, link=token)
    try:
        url = consent_url(settings, GOOGLE, sources, state, choose_account=True)
    except ValueError:
        return _page(request, "failed", status=400)
    return RedirectResponse(url, status_code=302)


async def finish_link(
    request: Request, session: AsyncSession, payload: dict, code: str | None
) -> HTMLResponse:
    """The consent screen came back for a customer's link. The connection goes to that company only."""
    settings = request.app.state.settings
    found = await read_link(session, settings.api_key, str(payload["link"]))
    if found is None or found[0] != payload["customer_id"]:
        return _page(request, "invalid", status=410)
    if await _platform_browser(request, session, found[0]):
        return _page(request, "admin", status=403)
    if not code:
        return _page(request, "failed", status=400)
    try:
        granted = await exchange_code(settings, GOOGLE, code)
    except RuntimeError:
        return _page(request, "failed", status=400)
    email = (granted.account_email or "").strip().lower()
    if not granted.refresh_token or not email:  # an account we cannot name is never attached
        return _page(request, "failed", status=400)
    ours = await session.scalar(
        select(User.id).where(User.role == "platform_admin", func.lower(User.email) == email).limit(1)
    )
    if ours is not None and not await is_member(session, found[0], email):
        return _page(request, "ours", status=403)
    company_id = found[0]
    set_link(await session.get(CustomerConfig, company_id), keep=False)  # one connection per link
    await save_connection(
        session,
        customer_id=company_id,
        platform=GOOGLE,
        refresh_token=seal_token(settings, granted.refresh_token),
        scopes=granted.scopes,
        account_email=granted.account_email,
    )
    await enable_customer_sources(session, company_id, list(payload.get("sources") or []))
    return _page(request, "done")
