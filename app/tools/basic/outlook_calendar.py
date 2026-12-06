"""Outlook calendar implementations of the five basic tools."""

from __future__ import annotations

import asyncio

from app.connectors.microsoft_graph import GraphClient, GraphNotConfigured
from app.core.types import ToolContext
from app.tools.basic.common import clamp, public_item

NOT_CONFIGURED = {
    "error": "Outlook calendar is not configured. Set MICROSOFT_TENANT_ID, MICROSOFT_CLIENT_ID, MICROSOFT_CLIENT_SECRET, and MICROSOFT_USER."
}


async def search_items(
    ctx: ToolContext,
    query: str,
    date_from: str | None = None,
    date_to: str | None = None,
    item_type: str | None = None,
    parent: str | None = None,
    author: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
) -> dict:
    del parent
    if item_type and item_type not in {"event", "calendar"}:
        return {"items": []}
    return await _events(ctx, query, date_from, date_to, author, clamp(limit, 10, 50), cursor)


async def list_items(
    ctx: ToolContext,
    date_from: str | None = None,
    date_to: str | None = None,
    item_type: str | None = None,
    parent: str | None = None,
    author: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
) -> dict:
    del parent
    if item_type and item_type not in {"event", "calendar"}:
        return {"items": []}
    return await _events(ctx, "", date_from, date_to, author, clamp(limit, 25, 100), cursor)


async def read_item(ctx: ToolContext, item_id: str, max_chars: int | None = None) -> dict:
    client = GraphClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        event = await asyncio.to_thread(client.read_event, item_id)
    except GraphNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"Outlook calendar read failed: {exc}"}
    return {
        "source": "outlook_calendar",
        "item_id": event.get("id"),
        "name": event.get("name"),
        "author": event.get("author"),
        "date": event.get("date"),
        "item_type": "event",
        "text": (event.get("text") or "")[:200_000],
    }


async def _events(ctx, query, date_from, date_to, author, limit, cursor=None) -> dict:
    client = GraphClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        rows, next_cursor = await asyncio.to_thread(client.events, query, date_from, date_to, limit, cursor or None)
    except GraphNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"Outlook calendar search failed: {exc}"}
    if author:
        rows = [row for row in rows if author.lower() in (row.get("author") or "").lower()]
    result = {
        "items": [
            public_item(
                {
                    "item_id": row.get("id"),
                    "name": row.get("name"),
                    "date": row.get("date"),
                    "item_type": "event",
                    "author": row.get("author"),
                }
            )
            for row in rows
        ]
    }
    if next_cursor:
        result["next_cursor"] = next_cursor
    return result
