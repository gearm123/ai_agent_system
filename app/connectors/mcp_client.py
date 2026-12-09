"""A company's remote MCP servers (Streamable HTTP): list their tools, and offer the enabled ones to staff runs."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.connectors import mcp_oauth
from app.core.registry import ToolSpec
from app.core.types import ToolContext
from app.db.models import McpServer
from app.security.crypto import decrypt_text

logger = logging.getLogger(__name__)

CALL_TIMEOUT = 30.0
MAX_TOOLS = 100
_MAX_PAGES = 20
_MAX_SCHEMA_CHARS = 20_000


def http_client(headers: dict[str, str]) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(CALL_TIMEOUT))


@asynccontextmanager
async def _connect(url: str, headers: dict[str, str], refusals: list[int] | None = None) -> AsyncIterator[Client]:
    async with http_client(headers) as http:
        if refusals is not None:

            async def note(response: httpx2.Response) -> None:
                if response.status_code == 401 and response.request.method == "POST":
                    refusals.append(401)

            http.event_hooks = {"response": [note]}
        transport = streamable_http_client(url, http_client=http)
        async with Client(transport, cache=None, read_timeout_seconds=CALL_TIMEOUT) as client:
            yield client


def auth_headers(settings: Settings, server: McpServer) -> dict[str, str]:
    secret = decrypt_text(settings, server.secret_enc)
    if server.auth_type == "bearer":
        return {"Authorization": f"Bearer {secret}"}
    if server.auth_type == "header":
        return {server.header_name: secret}
    return {}


def _reason(exc: BaseException, headers: dict[str, str]) -> str:
    """A short message with no secret in it."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    if isinstance(exc, mcp_oauth.OAuthError):
        return str(exc)[:200]
    if isinstance(exc, TimeoutError):
        return f"No answer within {CALL_TIMEOUT:g} seconds."
    if not isinstance(exc, MCPError):
        return f"Could not connect ({type(exc).__name__})."
    text = " ".join(str(exc).split())
    for value in headers.values():
        text = text.replace(value, "***").replace(value.removeprefix("Bearer "), "***")
    return text[:200]


def _stored(tool: Any) -> dict[str, Any]:
    schema = tool.input_schema or {}
    if len(json.dumps(schema)) > _MAX_SCHEMA_CHARS:
        schema = {"type": "object"}
    notes = tool.annotations.model_dump(by_alias=True, exclude_none=True) if tool.annotations else {}
    return {"name": tool.name, "description": (tool.description or "")[:1000], "input_schema": schema, "annotations": notes}


async def _authorized(
    work: Callable[[list[int] | None], Awaitable[Any]],
    headers: dict[str, str],
    oauth: tuple[async_sessionmaker[AsyncSession], Settings, str] | None,
) -> Any:
    """Run one exchange with the server. With OAuth, a 401 refreshes the token and tries once more."""
    if oauth is None:
        async with asyncio.timeout(CALL_TIMEOUT):
            return await work(None)
    token = await mcp_oauth.access_token(*oauth)
    for again in (True, False):
        headers["Authorization"] = f"Bearer {token}"
        refusals: list[int] = []
        try:
            async with asyncio.timeout(CALL_TIMEOUT):
                return await work(refusals)
        except Exception:
            if not (again and refusals):  # a 401 means nothing ran, so repeating is safe
                raise
        token = await mcp_oauth.access_token(*oauth, rejected=token)


def _sessions(session: AsyncSession) -> async_sessionmaker[AsyncSession]:
    """Token refreshes commit on their own, apart from the caller's transaction."""
    return async_sessionmaker(session.bind, expire_on_commit=False, class_=AsyncSession)


async def _list(url: str, headers: dict[str, str], refusals: list[int] | None) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    async with _connect(url, headers, refusals) as client:
        cursor = None
        for _ in range(_MAX_PAGES):
            page = await client.list_tools(cursor=cursor)
            found.extend(_stored(tool) for tool in page.tools)
            cursor = page.next_cursor
            if not cursor or len(found) >= MAX_TOOLS:
                break
    return found[:MAX_TOOLS]


async def refresh_tools(settings: Settings, server: McpServer, session: AsyncSession) -> None:
    """Connect and store the tool list. On a failure the last good list stays and last_error says why.

    Everything is enabled on the first listing. A tool that appears later starts disabled.
    """
    headers: dict[str, str] = {}
    try:
        headers = auth_headers(settings, server)
        oauth = (_sessions(session), settings, server.id) if server.auth_type == "oauth" else None
        listed = await _authorized(lambda refusals: _list(server.url, headers, refusals), headers, oauth)
    except Exception as exc:
        server.last_error = _reason(exc, headers)
        logger.info("MCP listing failed for server %s: %s", server.id, type(exc).__name__)
        return
    first = server.tools is None
    kept = {item["name"]: item for item in server.tools or []}
    server.tools = [
        {
            **item,
            "enabled": kept.get(item["name"], {}).get("enabled", first),
            **{key: value for key, value in kept.get(item["name"], {}).items() if key == "read_only"},
        }
        for item in listed
    ]
    server.last_error = ""


def read_only(tool: dict[str, Any]) -> bool:
    """The admin's choice. Without one: on only for a readOnlyHint tool that is not also destructive."""
    if "read_only" in tool:
        return tool["read_only"] is True
    notes = tool.get("annotations") or {}
    return notes.get("readOnlyHint") is True and notes.get("destructiveHint") is not True


def offered_name(server_name: str, tool_name: str) -> str:
    return f"{server_name}__{re.sub(r'[^A-Za-z0-9_-]', '_', tool_name)}"[:64]


def _outcome(result: Any, max_chars: int) -> dict[str, Any]:
    text = "\n".join(
        block.text if block.type == "text" else f"[{block.type} content not shown]" for block in result.content
    )
    if not text and result.structured_content is not None:
        text = json.dumps(result.structured_content, ensure_ascii=False)
    if result.is_error:
        return {"error": text[:300] or "The connected tool reported an error."}
    if len(text) <= max_chars:
        return {"output": text}
    return {"output": text[:max_chars], "truncated": True, "note": "PARTIAL: the result was cut short."}


def _spec(
    settings: Settings, server: McpServer, tool: dict[str, Any], sessions: async_sessionmaker[AsyncSession]
) -> ToolSpec:
    url, headers, real_name = server.url, auth_headers(settings, server), tool["name"]
    oauth = (sessions, settings, server.id) if server.auth_type == "oauth" else None
    max_chars = 500_000  # a safety cap only: the result shaper fits it to the model

    async def call(ctx: ToolContext, /, **arguments: Any) -> dict[str, Any]:
        sent = dict(headers)

        async def work(refusals: list[int] | None) -> Any:
            async with _connect(url, sent, refusals) as client:
                return await client.call_tool(real_name, arguments)

        try:
            result = await _authorized(work, sent, oauth)
        except Exception as exc:
            logger.info("MCP call failed: %s", type(exc).__name__)
            return {"error": f"The connected tool failed. {_reason(exc, sent)}"}
        return _outcome(result, max_chars)

    schema = tool.get("input_schema") or {}
    return ToolSpec(
        name=offered_name(server.name, real_name),
        description=f"[Connected tool from {server.name}] {tool.get('description') or real_name}",
        parameters={**schema, "type": "object", "properties": schema.get("properties") or {}},
        implementation=call,
        side_effect=not read_only(tool),
        timeout=CALL_TIMEOUT * (3 if oauth else 1) + 5,  # a refresh and one retry
        external=True,
    )


async def company_specs(session: AsyncSession, settings: Settings, company_id: str) -> list[ToolSpec]:
    """The enabled tools of a company's servers. Callers decide who may be offered them."""
    servers = await session.scalars(select(McpServer).where(McpServer.company_id == company_id).order_by(McpServer.name))
    specs: dict[str, ToolSpec] = {}
    for server in servers:
        try:
            if server.auth_type == "oauth" and not mcp_oauth.load(settings, server).get("tokens"):
                continue  # not connected yet, or disconnected
            for tool in server.tools or []:
                if tool.get("enabled"):
                    spec = _spec(settings, server, tool, _sessions(session))
                    specs.setdefault(spec.name, spec)
        except Exception as exc:  # such as a secret the current key cannot read
            logger.warning("MCP server %s is not usable: %s", server.id, type(exc).__name__)
    return list(specs.values())
