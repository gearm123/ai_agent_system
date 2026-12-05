"""Ask a person to take over the conversation."""

from __future__ import annotations

import logging
import re

from app.core.handoff import HANDOFF_REPLY, LEAD_TEMPLATE, NOTIFY_REPLY, can_email_staff, pass_to_team, record_event, visitor_label
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.db.models import Contact, ContactSession, Conversation, Widget, utcnow
from app.db.repositories import get_conversation
from app.notifications.service import notify


logger = logging.getLogger(__name__)


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="escalate_to_human",
        description=(
            "Use it when the user asks for a person, when you can't find the answer or can't help "
            "after trying, or for complaints, refunds and sensitive issues. When the visitor gives a name, "
            "phone or email so that someone can contact them, call it with those details. Never say the "
            "request or the details were passed on unless this tool succeeded."
        ),
        parameters={
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "Why a person is needed."},
                "summary": {
                    "type": "string",
                    "description": "What the customer asked and what you already tried.",
                },
                "visitor_name": {"type": "string", "description": "The visitor's name, whenever they gave it."},
                "visitor_contact": {"type": "string", "description": "The visitor's phone or email, whenever they gave it."},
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
    name, contact = await _visitor(ctx, conversation, visitor_name, visitor_contact)
    await pass_to_team(
        ctx.session,
        conversation,
        contact={"name": name, "contact": contact} if name or contact else None,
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


async def _visitor(ctx: ToolContext, conversation: Conversation, name: str, contact: str) -> tuple[str, str]:
    """The details the visitor gave, else those of a signed-in customer."""
    known = await ctx.session.get(Contact, conversation.contact_id) if conversation.contact_id else None
    signed = known is not None and not known.is_guest
    name = (name or "").strip() or ((known.name or "") if signed else "")
    contact = (contact or "").strip() or ((known.email or "") if signed else "")
    return name.strip(), contact.strip()


async def _notify(
    ctx: ToolContext,
    conversation: Conversation,
    widget: Widget,
    reason: str,
    summary: str,
    visitor_name: str,
    visitor_contact: str,
) -> dict:
    """List it in the Inbox and queue an email to a person. The agent keeps the conversation."""
    name, contact = await _visitor(ctx, conversation, visitor_name, visitor_contact)
    if not name or not _reachable(contact):
        return {"error": "Ask the visitor for their name and a phone number or email first, then call escalate_to_human again with visitor_name and visitor_contact."}
    reason = (reason or "").strip() or "the assistant could not help"
    link = f"{ctx.settings.public_base_url.rstrip('/')}/app/inbox?conversation={conversation.id}"
    who = visitor_label(conversation)
    subject = f"A {'website visitor' if who == 'Visitor' else who} needs a representative"
    body = (
        f"{who}: {name}\nContact: {contact}\nReason: {reason}\n"
        f"Summary: {(summary or '').strip()}\nConversation: {link}"
    )
    to = widget.handoff_email.strip()
    # The email is only queued here: SMTP can hang, and the lead must be saved before the tool times out.
    sendable = await can_email_staff(ctx.session, conversation.customer_id, ctx.settings)
    conversation.escalation_reason = reason
    conversation.escalation_summary = f"{name} ({contact}): {(summary or '').strip()}"
    conversation.escalation_contact = {"name": name, "contact": contact, "follow_up": True, "delivered": sendable}
    conversation.escalated_at = utcnow()
    event = f"Notified the team: {reason}" if sendable else "The handoff email could not be sent: no way to send email is set up."
    await record_event(ctx.session, conversation, event, run_id=ctx.run_id)
    if sendable:
        await notify(
            ctx.session,
            "",
            LEAD_TEMPLATE,
            {"email": to, "subject": subject, "text": body},
            ["email"],
            customer_id=conversation.customer_id,
            conversation_id=conversation.id,
            commit=False,
        )
    await ctx.session.commit()
    if not sendable:
        logger.warning("Handoff email not set up for company %s.", conversation.customer_id)
        return {"error": "The team could not be notified. Apologize and ask the visitor to try again later."}
    return {
        "status": "notified",
        "note": f"Tell the visitor, in your own words, that a representative will contact them soon (for example: \"{NOTIFY_REPLY}\"). Do not promise a time.",
    }
