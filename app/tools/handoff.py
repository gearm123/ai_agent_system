"""Ask a person to take over the conversation."""

from __future__ import annotations

import re

from app.channels.adapters import ChannelNotConfigured, send_email
from app.channels.lead_mail import lead_mail_settings
from app.core.handoff import HANDOFF_REPLY, NOTIFY_REPLY, pass_to_team, record_event
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.db.models import Contact, ContactSession, Conversation, Widget, utcnow
from app.db.repositories import get_conversation
from app.tools.email_tools import email_send


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="escalate_to_human",
        description=(
            "Use it when the user asks for a person, when you can't find the answer or can't help "
            "after trying, or for complaints, refunds and sensitive issues."
        ),
        parameters={
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "Why a person is needed."},
                "summary": {
                    "type": "string",
                    "description": "What the customer asked and what you already tried.",
                },
                "visitor_name": {"type": "string", "description": "The visitor's name, when this chat needs it."},
                "visitor_contact": {"type": "string", "description": "The visitor's phone or email, when this chat needs it."},
            },
            "required": ["reason", "summary"],
        },
        implementation=escalate_to_human,
    ))


async def escalate_to_human(
    ctx: ToolContext,
    reason: str,
    summary: str,
    visitor_name: str = "",
    visitor_contact: str = "",
) -> dict:
    target_id = ctx.parent_conversation_id or ctx.conversation_id
    conversation = await get_conversation(ctx.session, target_id)
    if conversation is None:
        return {"error": "Conversation not found."}
    widget = await _widget_of(ctx, conversation)
    if widget is not None and widget.handoff_mode == "notify" and widget.handoff_email.strip():
        return await _notify(ctx, conversation, widget, reason, summary, visitor_name, visitor_contact)
    await pass_to_team(
        ctx.session,
        conversation,
        reason=(reason or "").strip() or "the assistant could not help",
        summary=(summary or "").strip(),
        settings=ctx.settings,
        run_id=ctx.run_id,
    )
    return {"status": "handed_off", "reply": HANDOFF_REPLY}


async def _widget_of(ctx: ToolContext, conversation: Conversation) -> Widget | None:
    if not conversation.contact_session_id:
        return None
    row = await ctx.session.get(ContactSession, conversation.contact_session_id)
    return await ctx.session.get(Widget, row.widget_id) if row is not None else None


def _reachable(value: str) -> bool:
    text = value.strip()
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", text) or len(re.sub(r"\D", "", text)) >= 7)


async def _notify(
    ctx: ToolContext,
    conversation: Conversation,
    widget: Widget,
    reason: str,
    summary: str,
    visitor_name: str,
    visitor_contact: str,
) -> dict:
    """Tell a person by email. The agent keeps the conversation."""
    known = await ctx.session.get(Contact, conversation.contact_id) if conversation.contact_id else None
    signed = known is not None and not known.is_guest
    name = (visitor_name or "").strip() or (known.name if signed else "")
    contact = (visitor_contact or "").strip() or ((known.email or "") if signed else "")
    if not name.strip() or not _reachable(contact):
        return {"error": "Ask the visitor for their name and a phone number or email first, then call escalate_to_human again with visitor_name and visitor_contact."}
    reason = (reason or "").strip() or "the assistant could not help"
    link = f"{ctx.settings.public_base_url.rstrip('/')}/app/inbox?conversation={conversation.id}"
    subject = "A website visitor needs a representative"
    body = (
        f"Visitor: {name.strip()}\nContact: {contact}\nReason: {reason}\n"
        f"Summary: {(summary or '').strip()}\nConversation: {link}"
    )
    try:
        mail = lead_mail_settings(ctx.settings)
        if mail is not None:
            await send_email(mail, widget.handoff_email.strip(), body, {"subject": subject})
            sent = {}
        else:
            sent = await email_send(ctx, widget.handoff_email.strip(), subject, body)
    except ChannelNotConfigured:
        sent = {"error": "No way to send email is set up."}
    except Exception as exc:
        sent = {"error": f"Email send failed: {exc}"}
    if "error" in sent:
        return {"error": "The team could not be notified. Apologize and ask the visitor to try again later."}
    conversation.escalation_reason = reason
    conversation.escalation_summary = f"{name.strip()} ({contact}): {(summary or '').strip()}"
    conversation.escalated_at = utcnow()
    await record_event(ctx.session, conversation, f"Notified the team: {reason}", run_id=ctx.run_id)
    await ctx.session.commit()
    return {
        "status": "notified",
        "note": f"Tell the visitor, in your own words, that a representative will contact them soon (for example: \"{NOTIFY_REPLY}\"). Do not promise a time.",
    }
