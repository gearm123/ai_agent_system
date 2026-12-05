"""A company's remote MCP servers. Platform admins only: the server calls the address it is given."""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors import mcp_client
from app.db.models import Customer, McpServer, utcnow
from app.deps import get_session, identify
from app.security.crypto import encrypt_text

router = APIRouter(prefix="/mcp-servers", dependencies=[Depends(identify)])

_NAME = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)*")  # never "__", which separates it from the tool name
_HEADER = re.compile(r"[A-Za-z0-9-]{1,100}")


class ServerIn(BaseModel):
    name: str = Field(min_length=1, max_length=24)
    url: str = Field(min_length=1, max_length=2000)
    auth_type: Literal["none", "bearer", "header"] = "none"
    header_name: str = Field(default="", max_length=100)
    secret: str = Field(default="", max_length=4000)


class ToolIn(BaseModel):
    name: str = Field(min_length=1)
    enabled: bool | None = None
    read_only: bool | None = None


def _platform_admin(request: Request) -> None:
    actor = request.state.actor
    if not (actor.admin or getattr(actor, "platform_admin", False)):
        raise HTTPException(status_code=403, detail="Platform admin role is required.")


def _public(server: McpServer) -> dict:
    """The secret never leaves the server."""
    return {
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


async def _refresh(request: Request, session: AsyncSession, server: McpServer) -> dict:
    await mcp_client.refresh_tools(request.app.state.settings, server)
    server.checked_at = utcnow()
    await session.commit()
    return _public(server)


@router.get("/{company_id}")
async def list_servers(company_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> list[dict]:
    _platform_admin(request)
    found = await session.scalars(select(McpServer).where(McpServer.company_id == company_id).order_by(McpServer.name))
    return [_public(server) for server in found]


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
    if body.auth_type != "none" and not (secret and secret.isascii() and secret.isprintable()):
        raise HTTPException(status_code=400, detail="Enter the token or API key.")
    if await session.scalar(select(McpServer.id).where(McpServer.company_id == company_id, McpServer.name == name)):
        raise HTTPException(status_code=409, detail="This company already has a server with this name.")
    server = McpServer(
        company_id=company_id,
        name=name,
        url=url,
        auth_type=body.auth_type,
        header_name=header,
        secret_enc=encrypt_text(request.app.state.settings, secret) if body.auth_type != "none" else "",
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
    return _public(server)


@router.delete("/{company_id}/{server_id}")
async def delete_server(company_id: str, server_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    _platform_admin(request)
    await session.delete(await _server(session, company_id, server_id))
    await session.commit()
    return {"deleted": True}
