"""A company's remote MCP servers. Platform admins only: the server calls the address it is given."""

from __future__ import annotations

import json
import re
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.connect_link import MCP, link_state, set_link
from app.config import Settings
from app.connectors import mcp_client, mcp_oauth
from app.db.models import Customer, CustomerConfig, McpServer, utcnow
from app.deps import get_session, identify
from app.security.crypto import encrypt_text

router = APIRouter(prefix="/mcp-servers", dependencies=[Depends(identify)])

_NAME = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)*")  # never "__", which separates it from the tool name
_HEADER = re.compile(r"[A-Za-z0-9-]{1,100}")


class ServerIn(BaseModel):
    name: str = Field(min_length=1, max_length=24)
    url: str = Field(min_length=1, max_length=2000)
    auth_type: Literal["none", "bearer", "header", "oauth"] = "none"
    header_name: str = Field(default="", max_length=100)
    secret: str = Field(default="", max_length=4000)
    client_id: str = Field(default="", max_length=500)  # oauth, for a server that does not register apps itself
    client_secret: str = Field(default="", max_length=2000)


class ToolIn(BaseModel):
    name: str = Field(min_length=1)
    enabled: bool | None = None
    read_only: bool | None = None


def _platform_admin(request: Request) -> None:
    actor = request.state.actor
    if not (actor.admin or getattr(actor, "platform_admin", False)):
        raise HTTPException(status_code=403, detail="Platform admin role is required.")


def _public(settings: Settings, server: McpServer, config: CustomerConfig | None) -> dict:
    """The secret never leaves the server."""
    oauth = {}
    if server.auth_type == "oauth":
        oauth = {
            "status": mcp_oauth.status(settings, server),
            "redirect_uri": mcp_oauth.redirect_uri(settings),
            "link": link_state(settings, config, MCP + server.id),
        }
    return {
        **oauth,
        "id": server.id,
        "name": server.name,
        "url": server.url,
        "auth_type": server.auth_type,
        "header_name": server.header_name,
        "has_secret": bool(server.secret_enc),
        "last_error": server.last_error,
        "checked_at": server.checked_at.isoformat() if server.checked_at else "",
        "tools": [
            {
                "name": item["name"],
                "offered_name": mcp_client.offered_name(server.name, item["name"]),
                "description": item.get("description") or "",
                "input_schema": item.get("input_schema") or {},
                "annotations": item.get("annotations") or {},
                "read_only": mcp_client.read_only(item),
                "enabled": bool(item.get("enabled")),
            }
            for item in server.tools or []
        ],
    }


async def _server(session: AsyncSession, company_id: str, server_id: str) -> McpServer:
    server = await session.get(McpServer, server_id)
    if server is None or server.company_id != company_id:
        raise HTTPException(status_code=404, detail="MCP server not found.")
    return server


async def _shown(request: Request, session: AsyncSession, server: McpServer) -> dict:
    return _public(request.app.state.settings, server, await session.get(CustomerConfig, server.company_id))


async def _refresh(request: Request, session: AsyncSession, server: McpServer) -> dict:
    settings = request.app.state.settings
    if server.auth_type != "oauth" or mcp_oauth.load(settings, server).get("tokens"):
        await mcp_client.refresh_tools(settings, server, session)
        server.checked_at = utcnow()
        await session.commit()
        await session.refresh(server)  # a token refresh is saved by its own session
    return await _shown(request, session, server)


async def _drop_link(session: AsyncSession, server: McpServer) -> None:
    config = await session.get(CustomerConfig, server.company_id)
    if config is not None:
        set_link(config, keep=False, platform=MCP + server.id)


@router.get("/{company_id}")
async def list_servers(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    _platform_admin(request)
    found = await session.scalars(select(McpServer).where(McpServer.company_id == company_id).order_by(McpServer.name))
    config = await session.get(CustomerConfig, company_id)
    return [_public(request.app.state.settings, server, config) for server in found]


@router.post("/{company_id}")
async def add_server(company_id: str, body: ServerIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    if await session.get(Customer, company_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    name, url, secret = body.name.strip().lower(), body.url.strip(), body.secret.strip()
    if not _NAME.fullmatch(name):
        raise HTTPException(status_code=400, detail="The name needs English letters, digits or single underscores, starting with a letter.")
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise HTTPException(status_code=400, detail="Enter a full http or https address, without a user name or password.")
    header = body.header_name.strip() if body.auth_type == "header" else ""
    if body.auth_type == "header" and not _HEADER.fullmatch(header):
        raise HTTPException(status_code=400, detail="Enter a valid header name.")
    if body.auth_type in ("bearer", "header") and not (secret and secret.isascii() and secret.isprintable()):
        raise HTTPException(status_code=400, detail="Enter the token or API key.")
    client_id, client_secret = body.client_id.strip(), body.client_secret.strip()
    if body.auth_type == "oauth":
        if not mcp_oauth.safe_url(url):
            raise HTTPException(status_code=400, detail="OAuth sign-in needs an https address.")
        if client_secret and not client_id:
            raise HTTPException(status_code=400, detail="Enter the client ID that goes with the client secret.")
        secret = json.dumps({"client": {"id": client_id, "secret": client_secret, "manual": True}}) if client_id else ""
    elif body.auth_type == "none":
        secret = ""
    if await session.scalar(select(McpServer.id).where(McpServer.company_id == company_id, McpServer.name == name)):
        raise HTTPException(status_code=409, detail="This company already has a server with this name.")
    server = McpServer(
        company_id=company_id,
        name=name,
        url=url,
        auth_type=body.auth_type,
        header_name=header,
        secret_enc=encrypt_text(request.app.state.settings, secret),
    )
    session.add(server)
    await session.commit()
    return await _refresh(request, session, server)


@router.post("/{company_id}/{server_id}/refresh")
async def refresh_server(company_id: str, server_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    return await _refresh(request, session, await _server(session, company_id, server_id))


@router.patch("/{company_id}/{server_id}/tools")
async def set_tool(company_id: str, server_id: str, body: ToolIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    server = await _server(session, company_id, server_id)
    if not any(item["name"] == body.name for item in server.tools or []):
        raise HTTPException(status_code=404, detail="Tool not found.")
    changes = body.model_dump(exclude={"name"}, exclude_none=True)
    server.tools = [{**item, **changes} if item["name"] == body.name else item for item in server.tools]
    server.updated_at = utcnow()
    await session.commit()
    return await _shown(request, session, server)


async def _oauth_server(request: Request, session: AsyncSession, company_id: str, server_id: str) -> McpServer:
    _platform_admin(request)
    server = await _server(session, company_id, server_id)
    if server.auth_type != "oauth":
        raise HTTPException(status_code=400, detail="This server does not use OAuth sign-in.")
    return server


@router.post("/{company_id}/{server_id}/link")
async def make_link(company_id: str, server_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    """The current connect link, or a new one. Discovery and registration run first, so a problem shows here."""
    server = await _oauth_server(request, session, company_id, server_id)
    settings = request.app.state.settings
    if not settings.api_key:
        raise HTTPException(status_code=400, detail="Set API_KEY before making a connect link.")
    try:
        await mcp_oauth.prepare(settings, server, session)
    except mcp_oauth.OAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    config = await session.get(CustomerConfig, company_id)
    if config is None:
        config = CustomerConfig(customer_id=company_id)
        session.add(config)
    set_link(config, keep=True, platform=MCP + server.id)
    await session.commit()
    return await _shown(request, session, server)


@router.delete("/{company_id}/{server_id}/link")
async def revoke_link(company_id: str, server_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    server = await _oauth_server(request, session, company_id, server_id)
    await _drop_link(session, server)
    await session.commit()
    return await _shown(request, session, server)


@router.post("/{company_id}/{server_id}/disconnect")
async def disconnect(company_id: str, server_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    server = await _oauth_server(request, session, company_id, server_id)
    mcp_oauth.disconnect(request.app.state.settings, server)
    await _drop_link(session, server)
    await session.commit()
    return await _shown(request, session, server)


@router.delete("/{company_id}/{server_id}")
async def delete_server(company_id: str, server_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    server = await _server(session, company_id, server_id)
    await _drop_link(session, server)
    await session.delete(server)
    await session.commit()
    return {"deleted": True}
