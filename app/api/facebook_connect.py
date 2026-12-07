"""The Facebook half of a connect link: Meta returns here, and the customer chooses which Page to connect."""

from __future__ import annotations

import json
import logging
import time
from html import escape

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.connect_link import FACEBOOK, _page, _platform_browser, _stored, read_link, set_link
from app.channels import meta
from app.db.models import CustomerConfig, MetaPage, Widget, new_id, utcnow
from app.deps import get_session
from app.oauth.facebook import long_lived_token
from app.oauth.flow import read_state
from app.security.crypto import decrypt_text, encrypt_text

logger = logging.getLogger(__name__)

router = APIRouter()
CHOICE_MINUTES = 10


def _say(request: Request, key: str, status: int = 200, form: str = "") -> HTMLResponse:
    return _page(request, key, status=status, platform=FACEBOOK, form=form)


async def _pages(user_token: str) -> list[dict]:
    found = await meta.call(user_token, "GET", "me/accounts?fields=id,name,access_token,instagram_business_account&limit=100")
    return [page for page in found.get("data") or [] if page.get("id") and page.get("access_token")]


async def _open(request: Request, session: AsyncSession, link: str) -> tuple[str, HTMLResponse | None]:
    """The company of a link that still works in this browser, or the page that says why not."""
    found = await read_link(session, request.app.state.settings.api_key, link, FACEBOOK)
    if found is None:
        return "", _say(request, "invalid", 410)
    if await _platform_browser(request, session, found[0]):
        return "", _say(request, "admin", 403)
    return found[0], None


@router.get("/connections/facebook/callback")
async def callback(
    request: Request, session: AsyncSession = Depends(get_session), code: str | None = None, state: str | None = None
) -> HTMLResponse:
    settings = request.app.state.settings
    try:
        payload = read_state(settings.api_key, state or "", platform=FACEBOOK)
        link = str(payload["link"])
    except (ValueError, KeyError):
        return _say(request, "invalid", 410)
    company_id, refused = await _open(request, session, link)
    if refused is not None:
        return refused
    if company_id != payload["customer_id"]:
        return _say(request, "invalid", 410)
    if not code or not settings.meta_app_configured:  # no code: the customer declined
        return _say(request, "failed", 400)
    try:
        user_token = await long_lived_token(settings, code)
        pages = await _pages(user_token)
    except meta.MetaError as exc:
        logger.warning("Facebook sign-in failed for company %s: %s", company_id, exc)
        return _say(request, "failed", 400)
    if not pages:
        return _say(request, "nopages", 400)
    # Only the browser that signed in gets this. It is encrypted, so the token cannot be read from the page.
    ticket = encrypt_text(settings, json.dumps([link, user_token, int(time.time()) + CHOICE_MINUTES * 60]))
    choices = "".join(
        f'<p><label><input type="radio" name="page_id" value="{escape(str(page["id"]))}" required'
        f'{" checked" if len(pages) == 1 else ""}> <bdi>{escape(str(page.get("name") or page["id"]))}</bdi></label></p>'
        for page in pages
    )
    form = (
        '<form id="pick" method="post" action="../../public/facebook-page">'
        f'<input type="hidden" name="ticket" value="{escape(ticket)}">{choices}</form>'
    )
    return _say(request, "pick", form=form)


# Under /public/ so a staff cookie in the same browser does not demand a CSRF header. The ticket is the proof.
@router.post("/public/facebook-page")
async def choose_page(
    request: Request, session: AsyncSession = Depends(get_session), ticket: str = Form(""), page_id: str = Form("")
) -> HTMLResponse:
    settings = request.app.state.settings
    try:
        if not ticket.startswith("gAAAA"):  # decrypt_text passes other text through
            raise ValueError("not a ticket")
        link, user_token, expires = json.loads(decrypt_text(settings, ticket))
        if expires <= time.time():
            raise ValueError("expired")
    except Exception:
        return _say(request, "invalid", 410)
    company_id, refused = await _open(request, session, link)
    if refused is not None:
        return refused
    config = await session.get(CustomerConfig, company_id)
    widget = await session.get(Widget, _stored(config, FACEBOOK).get("widget_id") or "")
    row = await session.scalar(select(MetaPage).where(MetaPage.company_id == company_id))
    # A Page connected through the company's own app is not replaced from a link.
    if widget is None or widget.company_id != company_id or (row is not None and row.app_secret_enc):
        return _say(request, "failed", 400)
    try:
        page = next((item for item in await _pages(user_token) if str(item["id"]) == page_id), None)
        if page is None:
            return _say(request, "failed", 400)
        if await session.scalar(select(MetaPage.id).where(MetaPage.page_id == page_id, MetaPage.company_id != company_id)):
            return _say(request, "taken", 409)
        # Without this Meta sends the Page's messages nowhere, so a failure means not connected.
        await meta.call(str(page["access_token"]), "POST", f"{page_id}/subscribed_apps?subscribed_fields=messages")
    except meta.MetaError as exc:
        logger.warning("Could not connect a Facebook Page for company %s: %s", company_id, exc)
        return _say(request, "failed", 400)
    if row is None:
        row = MetaPage(id=new_id(), company_id=company_id, app_secret_enc="", verify_token_enc="")
        session.add(row)
    row.widget_id = widget.id
    row.page_id = page_id
    row.instagram_id = str((page.get("instagram_business_account") or {}).get("id") or "") or None
    row.token_enc = encrypt_text(settings, str(page["access_token"]))
    row.page_name = str(page.get("name") or "")[:200]
    row.updated_at = utcnow()
    set_link(config, keep=False, platform=FACEBOOK)  # one connection per link
    await session.commit()
    return _say(request, "done")
