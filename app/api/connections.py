"""Setup endpoints that send a company admin to a Google or Microsoft consent screen."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.connect_link import finish_link
from app.db.models import Customer
from app.db.repositories import (
    connection_rows,
    customer_source_names,
    enable_customer_sources,
    save_connection,
)
from app.deps import get_session, require_api_key
from app.companies import seal_token
from app.security.crypto import decrypt_text
from app.tools.email_tools import gmail_can_send
from app.oauth.flow import (
    PLATFORM_SOURCES,
    GrantedLogin,
    consent_url,
    exchange_code,
    read_state,
    sign_state,
    sources_for,
)

router = APIRouter()


class ConnectionStartIn(BaseModel):
    sources: list[str] = Field(default_factory=list)


class ConnectionStartOut(BaseModel):
    platform: str
    sources: list[str]
    url: str


class ConnectionOut(BaseModel):
    platform: str
    connected: bool
    needs_reconnect: bool = False
    can_send: bool = False
    account_email: str | None = None
    sources: list[str]


@router.get(
    "/customers/{customer_id}/connections",
    response_model=list[ConnectionOut],
    dependencies=[Depends(require_api_key)],
)
async def list_connections(customer_id: str, session: AsyncSession = Depends(get_session)) -> list[ConnectionOut]:
    await _require_customer(session, customer_id)
    stored = {row.platform: row for row in await connection_rows(session, customer_id)}
    enabled = set(await customer_source_names(session, customer_id) or [])
    listed = []
    for platform, catalog in PLATFORM_SOURCES.items():
        row = stored.get(platform)
        needs_reconnect = row is not None and row.status == "needs_reconnect"
        listed.append(
            ConnectionOut(
                platform=platform,
                connected=row is not None and bool(row.refresh_token) and not needs_reconnect,
                needs_reconnect=needs_reconnect,
                account_email=row.account_email if row else None,
                can_send=gmail_can_send(row.scopes) if row is not None else False,
                sources=[source for source in catalog if source in enabled],
            )
        )
    return listed


@router.post(
    "/customers/{customer_id}/connections/{platform}",
    response_model=ConnectionStartOut,
    dependencies=[Depends(require_api_key)],
)
async def start_connection(
    customer_id: str,
    platform: str,
    body: ConnectionStartIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> ConnectionStartOut:
    await _require_customer(session, customer_id)
    settings = request.app.state.settings
    try:
        sources = sources_for(platform, body.sources)
        stored = {row.platform: row for row in await connection_rows(session, customer_id)}
        granted = stored[platform].scopes if platform in stored else ""
        state = sign_state(settings.api_key, customer_id=customer_id, platform=platform, sources=sources)
        url = consent_url(settings, platform, sources, state, granted)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ConnectionStartOut(platform=platform, sources=sources, url=url)


@router.get("/connections/{platform}/callback", response_model=None)
async def connection_callback(
    platform: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> Response:
    if platform not in PLATFORM_SOURCES:
        raise HTTPException(status_code=404, detail="Unknown platform.")
    page = _return_page(request.app.state.settings.api_key, state, platform)
    if error:
        try:
            linked = read_state(request.app.state.settings.api_key, state or "", platform=platform)
        except ValueError:
            linked = {}
        if linked.get("link"):
            return await finish_link(request, session, linked, None)
        return RedirectResponse(f"{page}?connection_error={quote(error)}", status_code=302)
    if not code or not state:
        raise HTTPException(status_code=400, detail="The consent screen did not return a code.")
    settings = request.app.state.settings
    try:
        payload = read_state(settings.api_key, state, platform=platform)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if payload.get("link"):
        return await finish_link(request, session, payload, code)
    customer_id = str(payload["customer_id"])
    sources = list(payload.get("sources") or [])
    await _require_customer(session, customer_id)
    try:
        granted = await exchange_code(settings, platform, code)
    except RuntimeError as exc:
        return RedirectResponse(f"{page}?connection_error={quote(str(exc))}", status_code=302)
    if not granted.refresh_token:
        stored = {row.platform: row for row in await connection_rows(session, customer_id)}
        previous = stored.get(platform)
        if previous and previous.refresh_token:
            granted = GrantedLogin(
                decrypt_text(settings, previous.refresh_token),
                granted.scopes or previous.scopes,
                granted.account_email,
            )
        else:
            return RedirectResponse(
                f"{page}?connection_error={quote('The consent screen did not return a refresh token.')}",
                status_code=302,
            )
    await save_connection(
        session,
        customer_id=customer_id,
        platform=platform,
        refresh_token=seal_token(settings, granted.refresh_token),
        scopes=granted.scopes,
        account_email=granted.account_email,
    )
    await enable_customer_sources(session, customer_id, sources)
    return RedirectResponse(
        f"{page}?connected={quote(platform)}",
        status_code=302,
    )


def _return_page(secret: str, state: str | None, platform: str) -> str:
    """The staff page that started the connection, taken only from a state this server signed."""
    try:
        wanted = read_state(secret, state or "", platform=platform).get("return_to")
    except ValueError:
        wanted = ""
    return "/app/admin/setup" if wanted == "setup" else "/app/admin/sources"


async def _require_customer(session: AsyncSession, customer_id: str) -> Customer:
    customer = await session.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    return customer
