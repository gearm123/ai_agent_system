"""Mailbox implementations of the five basic tools."""

from __future__ import annotations

import asyncio

from app.connectors.imap_smtp import MailClient, MailNotConfigured
from app.connectors.mail_text import is_image_name, present_email_text
from app.core.types import ToolContext
from app.tools.basic.common import clamp, page_offset, public_item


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
    if item_type and item_type not in {"email", "message"}:
        return {"items": []}
    return await _messages(
        ctx,
        query=query,
        date_from=date_from,
        date_to=date_to,
        parent=parent,
        author=author,
        limit=clamp(limit, 10, 50),
        cursor=cursor,
    )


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
    if parent and parent.isdigit():
        return await _attachments(ctx, parent)
    if item_type and item_type not in {"email", "message"}:
        return {"items": []}
    return await _messages(
        ctx,
        query="",
        date_from=date_from,
        date_to=date_to,
        parent=parent,
        author=author,
        limit=clamp(limit, 25, 100),
        cursor=cursor,
    )


async def read_item(ctx: ToolContext, item_id: str, max_chars: int | None = None) -> dict:
    client = MailClient(ctx.settings)
    limit = 200_000
    try:
        if item_id.startswith("att:"):
            _, message_id, name = item_id.split(":", 2)
            loaded = await asyncio.to_thread(client.attachment_text, message_id, name)
            if loaded.get("error"):
                return loaded
            return {
                "source": "email",
                "item_id": item_id,
                "name": name,
                "item_type": "attachment",
                "parent": message_id,
                "text": (loaded.get("text") or "")[:limit],
            }
        message = await asyncio.to_thread(client.read_message, item_id)
    except MailNotConfigured:
        return {"error": "Email is not configured"}
    except Exception as exc:
        return {"error": f"Email read failed: {exc}"}
    if "error" in message:
        return message
    attachments: list[tuple[str, str]] = []
    for name in message.get("attachments") or []:
        if is_image_name(str(name)):
            continue
        loaded = await asyncio.to_thread(client.attachment_text, item_id, name)
        if loaded.get("text"):
            attachments.append((str(name), loaded["text"]))
    text, cleaned_characters = present_email_text(message.get("body") or "", attachments)
    return {
        "source": "email",
        "item_id": item_id,
        "name": message.get("subject"),
        "author": message.get("from"),
        "date": message.get("date"),
        "item_type": "email",
        "text": text[:limit],
        "cleaned_characters": cleaned_characters,
    }


async def _messages(
    ctx: ToolContext,
    *,
    query: str,
    date_from: str | None,
    date_to: str | None,
    parent: str | None,
    author: str | None,
    limit: int,
    cursor: str | None,
) -> dict:
    folder = parent or "INBOX"
    if folder.isdigit():
        return await _attachments(ctx, folder)
    client = MailClient(ctx.settings)
    offset = page_offset(cursor)
    try:
        rows = await asyncio.to_thread(
            client.search_messages,
            folder,
            query,
            author,
            date_from,
            limit + 1,
            date_to,
            offset,
        )
    except MailNotConfigured:
        return {"error": "Email is not configured"}
    except Exception as exc:
        return {"error": f"Email search failed: {exc}"}
    more = len(rows) > limit
    items = [
        public_item(
            {
                "item_id": row.get("id"),
                "name": row.get("subject"),
                "date": row.get("date"),
                "item_type": "email",
                "author": row.get("from"),
                "parent": folder,
            }
        )
        for row in rows[:limit]
    ]
    result: dict = {"items": items}
    if more:
        result["next_cursor"] = str(offset + limit)
    return result


async def _attachments(ctx: ToolContext, message_id: str) -> dict:
    client = MailClient(ctx.settings)
    try:
        message = await asyncio.to_thread(client.read_message, message_id)
    except MailNotConfigured:
        return {"error": "Email is not configured"}
    except Exception as exc:
        return {"error": f"Email read failed: {exc}"}
    if "error" in message:
        return message
    return {
        "items": [
            public_item(
                {
                    "item_id": f"att:{message_id}:{name}",
                    "name": name,
                    "item_type": "attachment",
                    "author": message.get("from"),
                    "parent": message_id,
                }
            )
            for name in message.get("attachments") or []
        ]
    }
