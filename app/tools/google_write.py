"""Google write tools: reply to and draft Gmail; create, update and cancel Google Calendar events.

The Google counterpart of outlook_write. None of these can be undone. By default each waits for approval, and they
are never offered to website or Telegram visitors. New mail is sent with email_send.
"""

from __future__ import annotations

import asyncio

from app.connectors.gmail import GmailClient
from app.connectors.google_calendar import CalendarClient
from app.connectors.google_workspace import GoogleNotConfigured
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.core.write_paths import GOOGLE_WRITE_TOOLS
from app.tools.email_tools import _google_connection

_SCOPE = "https://www.googleapis.com/auth/"
SEND_SCOPES = {_SCOPE + "gmail.send", _SCOPE + "gmail.compose", _SCOPE + "gmail.modify", "https://mail.google.com/"}
DRAFT_SCOPES = SEND_SCOPES - {_SCOPE + "gmail.send"}
EVENT_SCOPES = {_SCOPE + "calendar.events", _SCOPE + "calendar"}
RECONNECT = "Reconnect Google to allow this: the connection does not have the permission yet."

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
            "gmail_reply_email",
            "Reply to a Gmail message, or to everyone on it with reply_all." + _RULES,
            {"message_id": {**_S, "description": "Id of the message being answered."}, "body": {**_S, "description": "Plain-text reply."}, "reply_all": {"type": "boolean", "description": "Reply to all recipients."}},
            ["message_id", "body"],
            gmail_reply_email,
        ),
        (
            "gmail_create_draft",
            "Save an email as a draft in Gmail. It is not sent." + _RULES,
            {"to": {**_S, "description": "Recipient addresses, separated by commas."}, "subject": _S, "body": {**_S, "description": "Plain-text body."}, "cc": {**_S, "description": "Optional cc addresses."}},
            ["to", "subject", "body"],
            gmail_create_draft,
        ),
        (
            "google_calendar_create_event",
            "Create a Google Calendar event. Attendees are invited." + _RULES,
            _EVENT,
            ["subject", "start", "end"],
            google_calendar_create_event,
        ),
        (
            "google_calendar_update_event",
            "Change a Google Calendar event. Give only the fields to change." + _RULES,
            {"event_id": {**_S, "description": "Id of the event."}, **_EVENT},
            ["event_id"],
            google_calendar_update_event,
        ),
        (
            "google_calendar_cancel_event",
            "Cancel a Google Calendar event and notify its attendees." + _RULES,
            {"event_id": {**_S, "description": "Id of the event."}},
            ["event_id"],
            google_calendar_cancel_event,
        ),
    ):
        assert name in GOOGLE_WRITE_TOOLS
        registry.register(ToolSpec(
            name=name,
            description=description,
            parameters={"type": "object", "properties": properties, "required": required},
            implementation=implementation,
            side_effect=True,
            timeout=90,
        ))


async def _run(ctx: ToolContext, client_type, needed: set[str], method: str, *args) -> dict:
    connection = await _google_connection(ctx)
    if connection is not None and not needed & set((connection.scopes or "").split()):
        return {"error": RECONNECT}
    client = client_type(ctx.settings)
    if not client.configured():
        return {"error": "Google is not configured. Connect Google first."}
    try:
        return await asyncio.to_thread(getattr(client, method), *args)
    except GoogleNotConfigured as exc:
        return {"error": str(exc)}
    except Exception as exc:
        return {"error": f"Google write failed: {exc}"}
    finally:
        client.close()


def _zone(ctx: ToolContext) -> str:
    return (ctx.settings.timezone or "").strip() or "UTC"


async def gmail_reply_email(ctx: ToolContext, message_id: str, body: str, reply_all: bool = False) -> dict:
    return await _run(ctx, GmailClient, SEND_SCOPES, "reply", message_id, body, bool(reply_all))


async def gmail_create_draft(ctx: ToolContext, to: str, subject: str, body: str, cc: str | None = None) -> dict:
    return await _run(ctx, GmailClient, DRAFT_SCOPES, "create_draft", to, subject, body, cc)


async def google_calendar_create_event(
    ctx: ToolContext, subject: str, start: str, end: str, attendees: str | None = None,
    location: str | None = None, body: str | None = None,
) -> dict:
    fields = {"subject": subject, "start": start, "end": end, "attendees": attendees, "location": location, "body": body, "time_zone": _zone(ctx)}
    return await _run(ctx, CalendarClient, EVENT_SCOPES, "create_event", fields)


async def google_calendar_update_event(
    ctx: ToolContext, event_id: str, subject: str | None = None, start: str | None = None, end: str | None = None,
    attendees: str | None = None, location: str | None = None, body: str | None = None,
) -> dict:
    fields = {"subject": subject, "start": start, "end": end, "attendees": attendees, "location": location, "body": body, "time_zone": _zone(ctx)}
    return await _run(ctx, CalendarClient, EVENT_SCOPES, "update_event", event_id, fields)


async def google_calendar_cancel_event(ctx: ToolContext, event_id: str) -> dict:
    return await _run(ctx, CalendarClient, EVENT_SCOPES, "cancel_event", event_id)
