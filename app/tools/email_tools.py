"""Email tools. Sending waits for approval. Reading returns an error when IMAP is not configured."""

from __future__ import annotations

import asyncio

from sqlalchemy import select

from app.connectors.gmail import GmailClient
from app.connectors.imap_smtp import MailClient, MailNotConfigured
from app.db.models import CustomerConnection
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="email_send",
        description="Send an email. Depending on the company's write rules it is sent now, waits for human approval, or is refused. The result says which.",
        parameters={
            "type": "object",
            "properties": {
                "to": {"type": "string", "description": "Recipient address."},
                "subject": {"type": "string", "description": "Subject line."},
                "body": {"type": "string", "description": "Plain-text body."},
                "cc": {"type": "string", "description": "Optional cc address."},
            },
            "required": ["to", "subject", "body"],
        },
        implementation=email_send,
        side_effect=True,
    ))
    registry.register(ToolSpec(
        name="email_draft_reply",
        description="Store a reply draft in the conversation. Does not send the email.",
        parameters={
            "type": "object",
            "properties": {
                "message_id": {"type": "string", "description": "Id of the email being answered."},
                "body": {"type": "string", "description": "Draft reply text."},
            },
            "required": ["message_id", "body"],
        },
        implementation=email_draft_reply,
    ))


def _client(ctx: ToolContext) -> MailClient:
    return MailClient(ctx.settings)


async def email_list_messages(
    ctx: ToolContext,
    folder: str = "INBOX",
    unread_only: bool = True,
    max_results: int = 20,
) -> dict:
    try:
        messages = await asyncio.to_thread(_client(ctx).list_messages, folder, unread_only, max_results)
    except MailNotConfigured:
        return {"error": "Email is not configured"}
    except Exception as exc:
        return {"error": f"Email list failed: {exc}"}
    return {"messages": messages}


async def email_read_message(ctx: ToolContext, message_id: str) -> dict:
    try:
        return await asyncio.to_thread(_client(ctx).read_message, message_id)
    except MailNotConfigured:
        return {"error": "Email is not configured"}
    except Exception as exc:
        return {"error": f"Email read failed: {exc}"}


async def email_get_attachment_text(ctx: ToolContext, message_id: str, attachment_name: str) -> dict:
    try:
        return await asyncio.to_thread(_client(ctx).attachment_text, message_id, attachment_name)
    except MailNotConfigured:
        return {"error": "Email is not configured"}
    except Exception as exc:
        return {"error": f"Attachment read failed: {exc}"}


NO_SEND_METHOD = "No sending method configured: reconnect Google with send permission, or add SMTP settings."
RECONNECT_TO_SEND = "Reconnect Google to allow sending email."


def gmail_can_send(scopes: str) -> bool:
    text = scopes or ""
    return "gmail.send" in text or "gmail.modify" in text or "mail.google.com" in text


async def _google_connection(ctx: ToolContext) -> CustomerConnection | None:
    if ctx.session is None or not ctx.customer_id:
        return None
    return await ctx.session.scalar(
        select(CustomerConnection).where(
            CustomerConnection.customer_id == ctx.customer_id,
            CustomerConnection.platform == "google",
        )
    )


async def email_send(ctx: ToolContext, to: str, subject: str, body: str, cc: str | None = None) -> dict:
    """Send through the connected Gmail account. SMTP is only used when Google is not connected."""
    connection = await _google_connection(ctx)
    if connection is not None:
        if not gmail_can_send(connection.scopes):
            return {"error": RECONNECT_TO_SEND}
        try:
            sent = await asyncio.to_thread(GmailClient(ctx.settings).send, to=to, subject=subject, body=body, cc=cc)
        except Exception as exc:
            return {"error": f"Email send failed: {exc}", "method": "gmail"}
        if not isinstance(sent, dict):
            sent = {"result": sent}
        sent["method"] = "gmail"
        return sent
    if ctx.settings.smtp_configured:
        try:
            sent = await asyncio.to_thread(_client(ctx).send, to=to, subject=subject, body=body, cc=cc)
        except MailNotConfigured:
            return {"error": NO_SEND_METHOD, "method": "smtp"}
        except Exception as exc:
            return {"error": f"Email send failed: {exc}", "method": "smtp"}
        if not isinstance(sent, dict):
            sent = {"result": sent}
        sent["method"] = "smtp"
        return sent
    return {"error": NO_SEND_METHOD}


async def email_draft_reply(ctx: ToolContext, message_id: str, body: str) -> dict:
    return {
        "message_id": message_id,
        "body": body,
        "status": "draft",
        "note": "Draft stored with this tool result. It was not sent.",
    }
