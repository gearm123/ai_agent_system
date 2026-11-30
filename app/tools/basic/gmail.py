"""Gmail implementations of the five basic tools."""

from __future__ import annotations

import asyncio

from app.connectors.gmail import GmailClient
from app.connectors.google_workspace import GoogleNotConfigured
from app.connectors.mail_text import is_image_name, present_email_text
from app.core.types import ToolContext
from app.tools.basic.common import clamp, public_item

NOT_CONFIGURED = {"error": "Gmail is not configured. Set GOOGLE_SERVICE_ACCOUNT_JSON and GOOGLE_DELEGATED_USER."}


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
    return await _messages(ctx, query, date_from, date_to, parent, author, clamp(limit, 10, 50), cursor)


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
    if parent and _is_message_id(parent):
        return await _attachments(ctx, parent)
    if item_type and item_type not in {"email", "message"}:
        return {"items": []}
    return await _messages(ctx, "", date_from, date_to, parent, author, clamp(limit, 25, 100), cursor)


async def read_item(ctx: ToolContext, item_id: str, max_chars: int | None = None) -> dict:
    client = GmailClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    limit = 200_000
    try:
        if item_id.startswith("att:"):
            _, message_id, attachment_id = item_id.split(":", 2)
            text = await asyncio.to_thread(client.attachment_text, message_id, attachment_id)
            return {"source": "gmail", "item_id": item_id, "name": attachment_id, "item_type": "attachment", "parent": message_id, "text": text[:limit]}
        message = await asyncio.to_thread(client.read, item_id)
    except GoogleNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"Gmail read failed: {exc}"}
    attachments: list[tuple[str, str]] = []
    for item in message.get("attachments") or []:
        name = str(item.get("name") or "")
        if is_image_name(name):
            continue
        loaded = await asyncio.to_thread(client.attachment_text, item_id, item["id"])
        if loaded:
            attachments.append((name, loaded))
    text, cleaned_characters = present_email_text(message.get("body") or "", attachments)
    return {
        "source": "gmail",
        "item_id": item_id,
        "name": message.get("subject"),
        "author": message.get("from"),
        "date": message.get("date"),
        "item_type": "email",
        "text": text[:limit],
        "cleaned_characters": cleaned_characters,
    }


def broader_mail_queries(query: str | None, author: str | None) -> list[tuple[str, str | None, str]]:
    """Follow-up searches when every word matched nothing."""
    words = {word.strip(".,").lower() for word in (query or "").split()}
    attempts: list[tuple[str, str | None, str]] = []
    if author and query:
        attempts.append(("", author, "sender only"))
    if words & {"paycheck", "payslip", "salary", "wage", "wages"}:
        attempts.append(("תלוש", author, "Hebrew term"))
        if author:
            attempts.append(("תלוש", None, "Hebrew term without the sender"))
    unique: list[tuple[str, str | None, str]] = []
    seen = {(query or "", author)}
    for item in attempts:
        key = (item[0], item[1])
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _with_attachments(item: dict, row: dict) -> dict:
    names = [str(name) for name in (row.get("attachment_names") or []) if str(name).strip()]
    item["has_attachments"] = bool(row.get("has_attachments") or names)
    item["attachment_names"] = names
    return item


async def _messages(ctx, query, date_from, date_to, parent, author, limit, cursor) -> dict:
    label = None
    if parent and not _is_message_id(parent):
        label = parent
    if parent and _is_message_id(parent):
        return await _attachments(ctx, parent)
    client = GmailClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        rows, token = await asyncio.to_thread(
            client.search, query, author, date_from, date_to, label, limit, cursor
        )
    except GoogleNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"Gmail search failed: {exc}"}
    result = {
        "items": [
            _with_attachments(
                public_item(
                    {
                        "item_id": row.get("id"),
                        "name": row.get("subject"),
                        "date": row.get("date"),
                        "item_type": "email",
                        "author": row.get("from"),
                        "parent": label or "INBOX",
                        "snippet": row.get("snippet"),
                    }
                ),
                row,
            )
            for row in rows
        ]
    }
    if token:
        result["next_cursor"] = token
    if result["items"] or result.get("error") or cursor:
        return result
    for next_query, next_author, reason in broader_mail_queries(query, author):
        wider = await _messages(ctx, next_query, date_from, date_to, parent, next_author, limit, None)
        if wider.get("error"):
            return wider
        if wider.get("items"):
            wider["note"] = f"No message matched every word. These are from a broader search ({reason})."
            return wider
    result["note"] = (
        "No messages matched. Gmail requires every word. "
        "Search again with fewer words, the sender only in author, a date range, or a Hebrew synonym."
    )
    return result


async def _attachments(ctx: ToolContext, message_id: str) -> dict:
    client = GmailClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        message = await asyncio.to_thread(client.read, message_id)
    except GoogleNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"Gmail read failed: {exc}"}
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


def _is_message_id(value: str) -> bool:
    return len(value) >= 12 and all(character in "0123456789abcdef" for character in value.lower())
