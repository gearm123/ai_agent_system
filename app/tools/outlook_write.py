"""Outlook write tools: send, reply and draft mail; create, update and cancel calendar events.

None of these can be undone. By default each waits for approval; only an explicit company write rule lets one run
at once, and only for a live staff request. They are never offered to website or Telegram visitors.
"""

from __future__ import annotations

import asyncio

from app.connectors.microsoft_graph import GraphClient, GraphNotConfigured
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.core.write_paths import OUTLOOK_WRITE_TOOLS

NOT_CONFIGURED = {"error": "Outlook is not configured. Connect Microsoft 365 first."}
_S = {"type": "string"}
_EVENT = {
    "subject": {**_S, "description": "Event title."},
    "start": {**_S, "description": "Start, local time as YYYY-MM-DDTHH:MM:SS, in the company time zone."},
    "end": {**_S, "description": "End, local time as YYYY-MM-DDTHH:MM:SS, in the company time zone."},
    "attendees": {**_S, "description": "Attendee addresses, separated by commas."},
    "location": {**_S, "description": "Place or link."},
    "body": {**_S, "description": "Plain-text description."},
}
_RULES = " This cannot be undone. Depending on the company's write rules it runs now, waits for human approval, or is refused. The result says which."


def register(registry: Registry) -> None:
    for name, description, properties, required, implementation in (
        (
            "outlook_send_email",
            "Send a new email from the connected Outlook account." + _RULES,
            {"to": {**_S, "description": "Recipient addresses, separated by commas."}, "subject": _S, "body": {**_S, "description": "Plain-text body."}, "cc": {**_S, "description": "Optional cc addresses."}},
            ["to", "subject", "body"],
            outlook_send_email,
        ),
        (
            "outlook_reply_email",
            "Reply to an Outlook message, or to everyone on it with reply_all." + _RULES,
            {"message_id": {**_S, "description": "Id of the message being answered."}, "body": {**_S, "description": "Plain-text reply."}, "reply_all": {"type": "boolean", "description": "Reply to all recipients."}},
            ["message_id", "body"],
            outlook_reply_email,
        ),
        (
            "outlook_create_draft",
            "Save an email as a draft in Outlook. It is not sent." + _RULES,
            {"to": {**_S, "description": "Recipient addresses, separated by commas."}, "subject": _S, "body": {**_S, "description": "Plain-text body."}, "cc": {**_S, "description": "Optional cc addresses."}},
            ["to", "subject", "body"],
            outlook_create_draft,
        ),
        (
            "outlook_create_event",
            "Create an Outlook calendar event. Attendees are invited." + _RULES,
            _EVENT,
            ["subject", "start", "end"],
            outlook_create_event,
        ),
        (
            "outlook_update_event",
            "Change an Outlook calendar event. Give only the fields to change." + _RULES,
            {"event_id": {**_S, "description": "Id of the event."}, **_EVENT},
            ["event_id"],
            outlook_update_event,
        ),
        (
            "outlook_cancel_event",
            "Cancel an Outlook calendar event and notify its attendees." + _RULES,
            {"event_id": {**_S, "description": "Id of the event."}, "comment": {**_S, "description": "Optional note to the attendees."}},
            ["event_id"],
            outlook_cancel_event,
        ),
    ):
        assert name in OUTLOOK_WRITE_TOOLS
        registry.register(ToolSpec(
            name=name,
            description=description,
            parameters={"type": "object", "properties": properties, "required": required},
            implementation=implementation,
            side_effect=True,
            timeout=90,
        ))


async def _run(ctx: ToolContext, work, *args, **kwargs) -> dict:
    client = GraphClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        return await asyncio.to_thread(work, client, *args, **kwargs)
    except GraphNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"Outlook write failed: {exc}"}


def _zone(ctx: ToolContext) -> str:
    return (ctx.settings.timezone or "").strip() or "UTC"


async def outlook_send_email(ctx: ToolContext, to: str, subject: str, body: str, cc: str | None = None) -> dict:
    return await _run(ctx, GraphClient.send_mail, to, subject, body, cc)


async def outlook_reply_email(ctx: ToolContext, message_id: str, body: str, reply_all: bool = False) -> dict:
    return await _run(ctx, GraphClient.reply_mail, message_id, body, bool(reply_all))


async def outlook_create_draft(ctx: ToolContext, to: str, subject: str, body: str, cc: str | None = None) -> dict:
    return await _run(ctx, GraphClient.create_draft, to, subject, body, cc)


async def outlook_create_event(
    ctx: ToolContext, subject: str, start: str, end: str, attendees: str | None = None,
    location: str | None = None, body: str | None = None,
) -> dict:
    fields = {"subject": subject, "start": start, "end": end, "attendees": attendees, "location": location, "body": body, "time_zone": _zone(ctx)}
    return await _run(ctx, GraphClient.create_event, fields)


async def outlook_update_event(
    ctx: ToolContext, event_id: str, subject: str | None = None, start: str | None = None, end: str | None = None,
    attendees: str | None = None, location: str | None = None, body: str | None = None,
) -> dict:
    fields = {"subject": subject, "start": start, "end": end, "attendees": attendees, "location": location, "body": body, "time_zone": _zone(ctx)}
    return await _run(ctx, GraphClient.update_event, event_id, fields)


async def outlook_cancel_event(ctx: ToolContext, event_id: str, comment: str | None = None) -> dict:
    return await _run(ctx, GraphClient.cancel_event, event_id, comment or "")
