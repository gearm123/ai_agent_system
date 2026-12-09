"""Website leads: validate, save on the Contact, tell the staff, push to a CRM through the write rules, emit a webhook."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.companies import load_company
from app.connectors.api_connections import API_TOOL, PRIMARY, PRIMARY_NAME, ApiConnection
from app.connectors.templates import LEAD_PRESETS
from app.core.handoff import handoff_recipients, notify_people, record_event
from app.core.types import ToolContext
from app.core.webhooks import emit
from app.core.write_policy import BLOCKED_MESSAGE, decide_write
from app.db.models import Contact, Conversation, CustomerConfig, utcnow
from app.db.repositories import get_conversation

logger = logging.getLogger(__name__)

PLACEHOLDERS = ("name", "email", "phone", "interest", "summary")
_PLACEHOLDER = re.compile(r"\{(" + "|".join(PLACEHOLDERS) + r")\}")
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
METHODS = ("POST", "PUT", "PATCH")
_DROP = object()


def clean_email(value: str) -> str:
    text = (value or "").strip()
    return text if _EMAIL.fullmatch(text) else ""


def clean_phone(value: str) -> str:
    text = (value or "").strip()
    return text if len(re.sub(r"\D", "", text)) >= 7 and re.fullmatch(r"[\d\s+().-]+", text) else ""


def render_body(template: str, values: dict[str, str]) -> Any:
    """The JSON template with the lead's values. Values are put into strings after parsing, so they cannot break the
    JSON. A string that held only placeholders and came out empty is left out, and so is a list item that lost a field."""

    def walk(node: Any) -> Any:
        if isinstance(node, str):
            if not _PLACEHOLDER.search(node):
                return node
            text = _PLACEHOLDER.sub(lambda match: values.get(match.group(1), ""), node)
            return text if re.search(r"\w", text) else _DROP
        if isinstance(node, list):
            kept = []
            for item in node:
                rendered = walk(item)
                if rendered is _DROP or (isinstance(item, dict) and isinstance(rendered, dict) and len(rendered) < len(item)):
                    continue
                kept.append(rendered)
            return kept if kept or not node else _DROP
        if isinstance(node, dict):
            rendered = {key: walk(value) for key, value in node.items()}
            rendered = {key: value for key, value in rendered.items() if value is not _DROP}
            return rendered if rendered or not node else _DROP
        return node

    result = walk(json.loads(template))
    return {} if result is _DROP else result


def mapping_for(config: dict, connection: Any) -> dict:
    """The saved request mapping, or the ready-made one of the connection's template when none was written."""
    preset = LEAD_PRESETS.get(getattr(connection, "template", "") or "", {})
    return {
        "method": (config.get("method") or preset.get("method") or "POST").upper(),
        "path": (config.get("path") or preset.get("path") or "").strip(),
        "body": (config.get("body") or preset.get("body") or "").strip(),
    }


def check_config(config: dict, connections: list) -> str:
    """Why these settings cannot be saved, or an empty string."""
    if not config.get("enabled"):
        return ""
    connection = next((item for item in connections if item.id == config.get("connection")), None)
    if connection is None or connection.kind != "rest":
        return "Choose one of the REST API connections."
    mapping = mapping_for(config, connection)
    if mapping["method"] not in METHODS:
        return "The method must be POST, PUT or PATCH."
    if not mapping["path"].startswith("/") or ".." in mapping["path"]:
        return "The path must begin with /."
    try:
        if not isinstance(render_body(mapping["body"], {}), dict):
            return "The body must be a JSON object."
    except ValueError:
        return "The body must be valid JSON."
    return ""


async def save_lead(
    ctx: ToolContext,
    conversation: Conversation,
    *,
    name: str,
    email: str,
    phone: str,
    interest: str,
    summary: str,
) -> tuple[Contact, bool]:
    """The lead on the conversation's Contact, which is made when there is none. True when it is the first capture."""
    contact = await ctx.session.get(Contact, conversation.contact_id) if conversation.contact_id else None
    if contact is None:
        contact = Contact(company_id=conversation.customer_id, is_guest=True)
        ctx.session.add(contact)
        await ctx.session.flush()
        conversation.contact_id = contact.id
    first = contact.lead_at is None
    if contact.is_guest or not contact.name:
        contact.name = name[:200]
    if email and (contact.is_guest or not contact.email):
        contact.email = email[:320]
    contact.phone = phone[:50] or contact.phone
    contact.lead_interest = interest
    contact.lead_summary = summary
    contact.lead_at = contact.lead_at or utcnow()
    contact.lead_conversation_id = contact.lead_conversation_id or conversation.id
    contact.updated_at = utcnow()
    await ctx.session.flush()
    return contact, first


async def tell_staff(ctx: ToolContext, conversation: Conversation, contact: Contact, email: str, phone: str) -> str:
    link = f"/app/inbox?conversation={conversation.id}"
    line = " · ".join(part for part in (contact.name, email, phone) if part)
    people = await handoff_recipients(ctx.session, conversation.customer_id)
    await notify_people(
        ctx.session,
        people,
        "lead_captured",
        {
            "contact": line,
            "interest": contact.lead_interest,
            "summary": contact.lead_summary,
            "link": f"{ctx.settings.public_base_url.rstrip('/')}{link}",
            "subject": "New website lead",
        },
        ctx.settings,
        conversation,
    )
    if conversation.handled_by == "agent":  # the agent keeps the chat; the lead is listed in the Inbox as a follow-up
        conversation.escalation_reason = f"Lead: {contact.lead_interest}"[:500]
        conversation.escalation_summary = contact.lead_summary
        conversation.escalation_contact = {"name": contact.name, "contact": email or phone, "follow_up": True, "delivered": True}
        conversation.escalated_at = conversation.escalated_at or utcnow()
    return link


async def lead_target(session: Any, settings: Any, company: Any, config: dict) -> Any:
    """The connection chosen for the push: the primary Company API (when it has an address) or an additional one."""
    if config.get("connection") == PRIMARY:
        row = await session.get(CustomerConfig, company.customer_id)
        if not (company.company_api_base_url or "").strip():
            return None
        return ApiConnection(id=PRIMARY, slug="", name=company.company_api_name or PRIMARY_NAME, template=(row.company_api_template if row else "") or "")
    return next((item for item in company.company_api_connections if item.id == config.get("connection")), None)


def _tool(connection: Any) -> str:
    return API_TOOL if connection.id == PRIMARY else connection.tool


async def _run_unapproved(ctx: ToolContext, company: Any, connection: Any, args: dict) -> dict:
    """The lead push alone, without approval: with its change record, as a write that runs is. None when it must wait."""
    from asyncio import wait_for

    from app.core.changes import ChangeNotSaved, abandon_change, begin_change, prepare_change, record_change, with_static_body
    from app.tools.company_api import company_api_request, connection_spec

    tool = _tool(connection)
    plan = await prepare_change(ctx, company, tool, args)
    if plan.error:
        return {"status": "failed", "error": plan.error}
    if plan.match is not None and not plan.reversible:
        return {}  # a mapped record that could not be read first: a person decides
    try:
        change_id = await begin_change(ctx, tool, args, plan)
    except ChangeNotSaved as exc:
        return {"status": "failed", "error": str(exc)}
    sent = with_static_body(plan, args)
    send = company_api_request if connection.id == PRIMARY else connection_spec(connection).implementation
    try:
        result = await wait_for(send(ctx, **sent), timeout=ctx.settings.tool_timeout_seconds)
    except Exception as exc:
        await abandon_change(ctx, change_id)
        return {"status": "failed", "error": f"{type(exc).__name__}: the CRM did not answer."}
    if not isinstance(result, dict) or "error" in result:
        await abandon_change(ctx, change_id)
        return {"status": "failed", "error": str((result or {}).get("error", "The CRM refused the request."))[:300]}
    change = await record_change(ctx, tool, sent, result, plan, change_id)
    return {"status": "applied", "connection": connection.name, "change_id": change}


async def push_to_crm(ctx: ToolContext, conversation: Conversation, contact: Contact, values: dict[str, str]) -> dict:
    """One request to the chosen connection, through the company's write rules. Never raises. Returns the push state."""
    row = await ctx.session.get(CustomerConfig, conversation.customer_id)
    config = dict((row.lead_config if row else None) or {})
    if not config.get("enabled"):
        return {}
    try:
        company = await load_company(ctx.session, ctx.settings, conversation.customer_id)
        connection = await lead_target(ctx.session, ctx.settings, company, config)
        if connection is None or connection.kind != "rest":
            return {"status": "failed", "error": "The CRM connection was removed or is not a REST API."}
        mapping = mapping_for(config, connection)
        args = {
            "method": mapping["method"],
            "path": mapping["path"],
            "body": render_body(mapping["body"], values),
            "summary": f"Add lead {values['name']} to {connection.name}",
        }
        tool = _tool(connection)
        # A lead is never a live request from staff, so the rules treat it as an automation: a person approves it,
        # unless the company turned on pushing leads without approval. A block rule still applies.
        decision = decide_write(company, tool, args, "automation")
        if decision == "block":
            return {"status": "failed", "error": BLOCKED_MESSAGE}
        if config.get("auto"):
            done = await _run_unapproved(ctx, company, connection, args)
            if done:
                return done
        from app.core.approvals import queue_approval

        approval = await queue_approval(
            ctx.session,
            customer_id=conversation.customer_id,
            agent_name=ctx.agent_name,
            conversation_id=conversation.id,
            run_id=ctx.run_id,
            action=tool,
            args={key: value for key, value in args.items() if key != "summary"},
            summary=args["summary"],
            context=ctx.context,
            user_id=ctx.user_id,
        )
        return {"status": "pending_approval", "approval_id": approval.id, "connection": connection.name}
    except Exception as exc:
        logger.warning("Lead push failed for company %s: %s", conversation.customer_id, type(exc).__name__)
        return {"status": "failed", "error": f"{type(exc).__name__}: could not queue the CRM push."}


async def capture(
    ctx: ToolContext,
    *,
    name: str,
    email: str,
    phone: str,
    interest: str,
    summary: str,
) -> dict:
    """Save a consented lead. The first capture tells the staff, pushes to the CRM and emits lead.created."""
    target_id = ctx.parent_conversation_id or ctx.conversation_id
    conversation = await get_conversation(ctx.session, target_id)
    if conversation is None:
        return {"error": "Conversation not found."}
    contact, first = await save_lead(ctx, conversation, name=name, email=email, phone=phone, interest=interest, summary=summary)
    values = {"name": name, "email": email, "phone": phone, "interest": interest, "summary": summary}
    retry = not first and (contact.lead_push or {}).get("status") == "failed"
    if first or retry:  # a second capture updates the lead; it is sent again only when the first push failed
        push = await push_to_crm(ctx, conversation, contact, values)
        if push:
            contact.lead_push = push
    link = f"/app/inbox?conversation={conversation.id}"
    if first:
        link = await tell_staff(ctx, conversation, contact, email, phone)
    push = contact.lead_push or {}
    note = ("Lead captured: " if first else "Lead updated: ") + " · ".join(part for part in (contact.name, email, phone, interest) if part)
    if push.get("status") == "failed":
        note += f". CRM push failed: {push.get('error', '')}"
    elif push.get("status") == "applied":
        note += ". Added to the CRM."
    elif push.get("status") == "pending_approval":
        note += ". CRM push is waiting for approval."
    await record_event(ctx.session, conversation, note, run_id=ctx.run_id)
    await ctx.session.commit()
    if first:
        await emit(ctx.session, conversation.customer_id, "lead.created", {
            "contact_id": contact.id,
            "name": contact.name,
            "email": email,
            "phone": phone,
            "interest": interest,
            "link": link,
        })
    return {
        "status": "saved" if first else "updated",
        "note": "Tell the visitor, in your own words, that a representative will contact them soon. Do not promise a time.",
    }
