"""Outlook mail implementations of the five basic tools."""

from __future__ import annotations

import asyncio

from app.connectors.mail_text import present_email_text
from app.connectors.microsoft_graph import GraphClient, GraphNotConfigured
from app.core.types import ToolContext
from app.tools.basic.common import clamp, page_offset, public_item

NOT_CONFIGURED = {
    "error": "Outlook mail is not configured. Set MICROSOFT_TENANT_ID, MICROSOFT_CLIENT_ID, MICROSOFT_CLIENT_SECRET, and MICROSOFT_USER."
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
    if item_type and item_type not in {"email", "message"}:
        return {"items": []}
    return await _messages(ctx, query, date_from, date_to, author, clamp(limit, 10, 50), cursor)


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
    if parent:
        return await _attachments(ctx, parent)
    if item_type and item_type not in {"email", "message"}:
        return {"items": []}
    return await _messages(ctx, "", date_from, date_to, author, clamp(limit, 25, 100), cursor)


async def read_item(ctx: ToolContext, item_id: str, max_chars: int | None = None) -> dict:
    client = GraphClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    limit = 200_000
    try:
        if item_id.startswith("att:"):
            _, message_id, attachment_id = item_id.split(":", 2)
            text = await asyncio.to_thread(client.attachment_text, message_id, attachment_id)
            return {"source": "outlook_mail", "item_id": item_id, "item_type": "attachment", "parent": message_id, "text": text[:limit]}
        message = await asyncio.to_thread(client.read_message, item_id)
    except GraphNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"Outlook read failed: {exc}"}
    text, cleaned_characters = present_email_text(message.get("body") or "")
    return {
        "source": "outlook_mail",
        "item_id": item_id,
        "name": message.get("subject"),
        "author": message.get("from"),
        "date": message.get("date"),
        "item_type": "email",
        "text": text[:limit],
        "cleaned_characters": cleaned_characters,
    }


async def _messages(ctx, query, date_from, date_to, author, limit, cursor) -> dict:
    client = GraphClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        rows, next_skip = await asyncio.to_thread(
            client.messages, query, author, date_from, date_to, limit, page_offset(cursor)
        )
    except GraphNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"Outlook search failed: {exc}"}
    result = {
        "items": [
            public_item(
                {
                    "item_id": row.get("id"),
                    "name": row.get("subject"),
                    "date": row.get("date"),
                    "item_type": "email",
                    "author": row.get("from"),
                }
            )
            for row in rows
        ]
    }
    if next_skip is not None:
        result["next_cursor"] = str(next_skip)
    return result


async def _attachments(ctx: ToolContext, message_id: str) -> dict:
    client = GraphClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        message = await asyncio.to_thread(client.read_message, message_id)
    except GraphNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"Outlook read failed: {exc}"}
    return {
        "items": [
            public_item(
                {
                    "item_id": f"att:{message_id}:{item['id']}",
                    "name": item["name"],
                    "item_type": "attachment",
                    "author": message.get("from"),
                    "parent": message_id,
                }
            )
            for item in message.get("attachments") or []
        ]
    }
