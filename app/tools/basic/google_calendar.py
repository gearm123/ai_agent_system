"""Google Calendar implementations of the five basic tools."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.connectors.google_calendar import FUTURE_DAYS, CalendarClient
from app.connectors.google_workspace import GoogleNotConfigured
from app.core.types import ToolContext
from app.tools.basic.common import clamp, public_item

NOT_CONFIGURED = {"error": "Google Calendar is not configured. Set GOOGLE_SERVICE_ACCOUNT_JSON and GOOGLE_DELEGATED_USER."}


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
    if item_type and item_type not in {"event", "calendar"}:
        return {"items": []}
    return await _events(ctx, query, date_from, date_to, parent, author, clamp(limit, 10, 50), cursor)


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
    if item_type and item_type not in {"event", "calendar"}:
        return {"items": []}
    return await _events(ctx, "", date_from, date_to, parent, author, clamp(limit, 25, 100), cursor)


async def read_item(ctx: ToolContext, item_id: str, max_chars: int | None = None) -> dict:
    client = CalendarClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        event = await asyncio.to_thread(client.read, item_id, "primary")
    except GoogleNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"Calendar read failed: {exc}"}
    event["text"] = (event.get("text") or "")[:200_000]
    event["source"] = "google_calendar"
    event["item_id"] = event.pop("id")
    event["item_type"] = "event"
    return event


def _from_today(ctx: ToolContext, query: str, date_from: str | None, date_to: str | None) -> tuple[str | None, str | None]:
    """An undated browse is today through the next 180 days. A keyword search can still look at older events."""
    if query or date_from or date_to:
        return date_from, date_to
    try:
        zone = ZoneInfo((ctx.settings.timezone or "").strip() or "UTC")
    except Exception:
        zone = ZoneInfo("UTC")
    today = datetime.now(zone).date()
    return today.isoformat(), (today + timedelta(days=FUTURE_DAYS)).isoformat()


async def _events(ctx, query, date_from, date_to, parent, author, limit, cursor) -> dict:
    client = CalendarClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    date_from, date_to = _from_today(ctx, query, date_from, date_to)
    try:
        rows, token = await asyncio.to_thread(
            client.search, query, date_from, date_to, parent or "primary", limit, cursor
        )
    except GoogleNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"Calendar search failed: {exc}"}
    if author:
        rows = [row for row in rows if author.lower() in (row.get("author") or "").lower()]
    result = {
        "from": date_from,
        "to": date_to,
        "items": [
            public_item(
                {
                    "item_id": row.get("id"),
                    "name": row.get("name"),
                    "date": row.get("date"),
                    "item_type": "event",
                    "author": row.get("author"),
                    "parent": parent or "primary",
                }
            )
            for row in rows
        ]
    }
    if token:
        result["next_cursor"] = token
    return result
