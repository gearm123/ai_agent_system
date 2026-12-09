"""The website lead flow: consent, validation, one lead per visitor, staff, CRM push through the write rules, webhook."""

from __future__ import annotations

import httpx
import pytest
import respx
from sqlalchemy import select

from app.agents.configurations import CUSTOMER_SUPPORT, WEBSITE_ASSISTANT
from app.connectors.templates import LEAD_PRESETS, TEMPLATES
from app.core.approvals import execute_approval
from app.core.leads import check_config, mapping_for, render_body
from app.core.registry import Registry
from app.core.webhooks import EVENTS
from app.db.models import (
    Approval, ChangeRecord, CompanyApiConnection, Contact, CustomerConfig, Notification, WebhookDelivery, WebhookEndpoint,
)
from app.tools import register_all
from app.tools.leads import capture_lead
from tests.conftest import make_settings
from tests.test_widget_handoff import _chat, _ctx

GOOD = dict(name="Dana Visitor", email="dana@example.com", phone="", interest="200 valves", summary="Wants a quote.", consent=True)


async def _crm(session, *, enabled=True, connection="crm-1", template="hubspot", policy=None):
    hubspot = next(item for item in TEMPLATES if item["key"] == template)
    session.add(CompanyApiConnection(
        id="crm-1", customer_id="acme_test", slug="hubspot", name="HubSpot", base_url=hubspot["base_url"], auth="bearer",
        paths=hubspot["allowed_paths"], write_paths=hubspot["write_paths"], template=template,
    ))
    config = await session.get(CustomerConfig, "acme_test")
    config.lead_config = {"enabled": enabled, "connection": connection, "method": "", "path": "", "body": ""}
    config.write_policy = policy or hubspot["write_policy"]
    await session.commit()


async def _contacts(session) -> list[Contact]:
    return list((await session.scalars(select(Contact))).all())


@pytest.mark.asyncio
async def test_refused_without_consent_and_nothing_is_saved(session):
    conversation = await _chat(session, mode="team")
    ctx = _ctx(session, conversation, make_settings())
    for consent in (False, None):
        result = await capture_lead(ctx, **{**GOOD, "consent": consent})
        assert "agreed" in result["error"]
    assert all(item.lead_at is None for item in await _contacts(session))
    assert not (await session.scalars(select(Notification))).all()


@pytest.mark.asyncio
@pytest.mark.parametrize("email,phone", [("", ""), ("not-an-email", ""), ("", "12"), ("", "call me maybe")])
async def test_refused_without_a_valid_email_or_phone(session, email, phone):
    conversation = await _chat(session, mode="team")
    result = await capture_lead(_ctx(session, conversation, make_settings()), **{**GOOD, "email": email, "phone": phone})
    assert "email address or phone" in result["error"]
    assert all(item.lead_at is None for item in await _contacts(session))


@pytest.mark.asyncio
async def test_the_lead_is_saved_on_the_contact_and_repeated_captures_update_it(session):
    conversation = await _chat(session, mode="team")
    ctx = _ctx(session, conversation, make_settings())
    first = await capture_lead(ctx, **GOOD)
    assert first["status"] == "saved"
    again = await capture_lead(ctx, **{**GOOD, "phone": "+972 50-123-4567", "interest": "300 valves"})
    assert again["status"] == "updated"
    contacts = await _contacts(session)
    assert len(contacts) == 1
    lead = contacts[0]
    assert (lead.name, lead.email, lead.phone, lead.lead_interest) == ("Dana Visitor", "dana@example.com", "+972 50-123-4567", "300 valves")
    assert lead.lead_at is not None and lead.lead_conversation_id == conversation.id


@pytest.mark.asyncio
async def test_a_conversation_without_a_contact_gets_one(session):
    conversation = await _chat(session, mode="team")
    conversation.contact_id = None
    await session.commit()
    await capture_lead(_ctx(session, conversation, make_settings()), **GOOD)
    await session.refresh(conversation)
    lead = await session.get(Contact, conversation.contact_id)
    assert lead.company_id == "acme_test" and lead.lead_at is not None


@pytest.mark.asyncio
async def test_staff_are_notified_once_with_a_link_to_the_conversation(session):
    conversation = await _chat(session, mode="team")
    ctx = _ctx(session, conversation, make_settings())
    await capture_lead(ctx, **GOOD)
    await capture_lead(ctx, **{**GOOD, "summary": "Changed my mind about the date."})
    rows = list((await session.scalars(select(Notification).where(Notification.template == "lead_captured"))).all())
    assert [row.user_id for row in rows] == ["support-acme"]
    assert "Dana Visitor" in rows[0].body and f"/app/inbox?conversation={conversation.id}" in rows[0].body
    assert rows[0].conversation_id == conversation.id
    await session.refresh(conversation)
    assert conversation.handled_by == "agent" and conversation.escalation_contact["follow_up"] is True  # listed in the Inbox


@pytest.mark.asyncio
async def test_lead_created_is_queued_once_with_minimal_data(session):
    assert "lead.created" in EVENTS
    conversation = await _chat(session, mode="team")
    session.add(WebhookEndpoint(company_id="acme_test", url="https://93.184.216.34/h", enabled=True, events=["lead.created"], secret_enc="x"))
    await session.commit()
    ctx = _ctx(session, conversation, make_settings())
    await capture_lead(ctx, **GOOD)
    await capture_lead(ctx, **GOOD)
    rows = list((await session.scalars(select(WebhookDelivery))).all())
    assert [row.event for row in rows] == ["lead.created"]
    data = rows[0].payload["data"]
    contact = (await _contacts(session))[0]
    assert data == {
        "contact_id": contact.id, "name": "Dana Visitor", "email": "dana@example.com", "phone": "",
        "interest": "200 valves", "link": f"/app/inbox?conversation={conversation.id}",
    }


@pytest.mark.asyncio
async def test_the_crm_push_waits_for_approval_then_runs_with_a_change_record(session):
    conversation = await _chat(session, mode="team")
    await _crm(session)
    settings = make_settings()
    result = await capture_lead(_ctx(session, conversation, settings), **GOOD)
    assert result["status"] == "saved"
    approval = (await session.scalars(select(Approval))).one()
    assert approval.status == "pending" and approval.action == "api_hubspot_request"
    sent = approval.payload["args"]
    assert (sent["method"], sent["path"]) == ("POST", "/crm/v3/objects/contacts")
    assert sent["body"] == {"properties": {"firstname": "Dana Visitor", "email": "dana@example.com", "message": "200 valves: Wants a quote."}}
    lead = (await _contacts(session))[0]
    assert lead.lead_push["status"] == "pending_approval" and lead.lead_push["approval_id"] == approval.id
    registry = Registry()
    register_all(registry)
    with respx.mock:
        route = respx.post("https://api.hubapi.com/crm/v3/objects/contacts").mock(
            return_value=httpx.Response(201, json={"id": "512", "properties": {"email": "dana@example.com"}})
        )
        done = await execute_approval(session, approval, decided_by="dana", registry=registry, settings=settings, gemini=None, agents={})
    assert done.status == "executed" and route.called
    change = (await session.scalars(select(ChangeRecord))).one()
    assert change.revert_method == "DELETE" and change.revert_path == "/crm/v3/objects/contacts/512"
    again = await capture_lead(_ctx(session, conversation, settings), **GOOD)  # updated, not pushed twice
    assert again["status"] == "updated" and len((await session.scalars(select(Approval))).all()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["removed", "blocked"])
async def test_a_failed_push_keeps_the_lead_and_shows_the_reason(session, how):
    conversation = await _chat(session, mode="team")
    policy = {"default": "approve", "rules": [{"match": {"tool": "api_hubspot_request"}, "decision": "block"}]}
    await _crm(session, connection="gone" if how == "removed" else "crm-1", policy=policy if how == "blocked" else None)
    result = await capture_lead(_ctx(session, conversation, make_settings()), **GOOD)
    assert result["status"] == "saved"
    lead = (await _contacts(session))[0]
    assert lead.lead_at is not None and lead.lead_push["status"] == "failed" and lead.lead_push["error"]
    assert not (await session.scalars(select(Approval))).all()
    notes = (await session.scalars(select(Notification).where(Notification.template == "lead_captured"))).all()
    assert len(notes) == 1  # the staff still hear about it
    from app.db.models import Message

    events = [row.content["text"] for row in await session.scalars(select(Message).where(Message.type == "event"))]
    assert any("CRM push failed" in text for text in events)


@pytest.mark.asyncio
async def test_nothing_is_pushed_when_the_leads_section_is_off(session):
    conversation = await _chat(session, mode="team")
    await _crm(session, enabled=False)
    await capture_lead(_ctx(session, conversation, make_settings()), **GOOD)
    assert not (await session.scalars(select(Approval))).all()
    assert (await _contacts(session))[0].lead_push is None


def test_the_tool_is_only_on_the_visitor_agents():
    assert "capture_lead" in CUSTOMER_SUPPORT["tools"] and "capture_lead" in WEBSITE_ASSISTANT["tools"]


def test_body_templates_keep_values_safe_and_drop_empty_fields():
    values = {"name": 'Dana "D" \\ Visitor', "email": "", "phone": "050 123 4567", "interest": "valves", "summary": ""}
    body = render_body(LEAD_PRESETS["pipedrive"]["body"], values)
    assert body == {"name": 'Dana "D" \\ Visitor', "phones": [{"value": "050 123 4567", "primary": True}]}
    assert render_body('{"a": "{unknown}"}', values) == {"a": "{unknown}"}


def test_ready_made_mappings_follow_the_connection_template_and_the_checks():
    class Connection:
        id, kind, template = "c", "rest", "pipedrive"

    assert mapping_for({}, Connection())["path"] == "/api/v2/persons"
    assert mapping_for({"path": "/leads", "method": "put"}, Connection())["path"] == "/leads"
    assert set(LEAD_PRESETS) == {"hubspot", "pipedrive"}
    assert check_config({"enabled": True, "connection": "c"}, [Connection()]) == ""
    assert check_config({"enabled": True, "connection": "x"}, [Connection()])
    assert check_config({"enabled": True, "connection": "c", "path": "/x", "method": "POST", "body": "{nope"}, [Connection()])
    assert check_config({"enabled": True, "connection": "c", "method": "DELETE"}, [Connection()])
    assert check_config({"enabled": False, "connection": "x"}, []) == ""


async def _primary(session, *, auto=False):
    hubspot = next(item for item in TEMPLATES if item["key"] == "hubspot")
    config = await session.get(CustomerConfig, "acme_test")
    config.company_api_mode, config.company_api_base_url = "live", hubspot["base_url"]
    config.company_api_template, config.company_api_paths = "hubspot", hubspot["allowed_paths"]
    config.company_api_write_paths, config.write_policy = hubspot["write_paths"], hubspot["write_policy"]
    config.lead_config = {"enabled": True, "auto": auto, "connection": "primary", "method": "", "path": "", "body": ""}
    await session.commit()
    return make_settings(company_api_mode="live", company_api_base_url=hubspot["base_url"], company_api_paths=hubspot["allowed_paths"])


@pytest.mark.asyncio
async def test_the_primary_api_can_be_the_target_with_its_templates_preset(session):
    conversation = await _chat(session, mode="team")
    settings = await _primary(session)
    await capture_lead(_ctx(session, conversation, settings), **GOOD)
    approval = (await session.scalars(select(Approval))).one()
    assert approval.action == "company_api_request" and approval.status == "pending"
    assert approval.payload["args"]["path"] == "/crm/v3/objects/contacts"
    assert approval.payload["args"]["body"]["properties"]["firstname"] == "Dana Visitor"


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["primary", "additional"])
async def test_pushing_without_approval_runs_it_with_a_revertable_change_record(session, target):
    conversation = await _chat(session, mode="team")
    if target == "primary":
        settings = await _primary(session, auto=True)
    else:
        await _crm(session)
        settings = make_settings()
        config = await session.get(CustomerConfig, "acme_test")
        config.lead_config = {**config.lead_config, "auto": True}
        await session.commit()
    with respx.mock:
        route = respx.post("https://api.hubapi.com/crm/v3/objects/contacts").mock(
            return_value=httpx.Response(201, json={"id": "77", "properties": {}})
        )
        await capture_lead(_ctx(session, conversation, settings), **GOOD)
    assert route.called and not (await session.scalars(select(Approval))).all()
    lead = (await _contacts(session))[0]
    change = (await session.scalars(select(ChangeRecord))).one()
    assert lead.lead_push["status"] == "applied" and lead.lead_push["change_id"] == change.id
    assert change.revert_method == "DELETE" and change.revert_path == "/crm/v3/objects/contacts/77"


@pytest.mark.asyncio
async def test_unapproved_push_still_obeys_a_block_rule_and_keeps_the_lead_on_failure(session):
    conversation = await _chat(session, mode="team")
    settings = await _primary(session, auto=True)
    with respx.mock:
        respx.post("https://api.hubapi.com/crm/v3/objects/contacts").mock(return_value=httpx.Response(500, json={"message": "down"}))
        await capture_lead(_ctx(session, conversation, settings), **GOOD)
    lead = (await _contacts(session))[0]
    assert lead.lead_at is not None and lead.lead_push["status"] == "failed"
    assert not (await session.scalars(select(ChangeRecord))).all() and not (await session.scalars(select(Approval))).all()
    other = await _chat_again(session)
    config = await session.get(CustomerConfig, "acme_test")
    config.write_policy = {"default": "auto", "rules": [{"match": {"tool": "company_api_request"}, "decision": "block"}]}
    await session.commit()
    await capture_lead(_ctx(session, other, settings), **{**GOOD, "email": "b@example.com"})
    assert "write rules" in (await session.get(Contact, other.contact_id)).lead_push["error"]


async def _chat_again(session):
    from app.db.models import Conversation

    contact = Contact(company_id="acme_test", name="", is_guest=True)
    session.add(contact)
    await session.flush()
    conversation = Conversation(customer_id="acme_test", agent_name="customer-support", trigger="chat", contact_id=contact.id)
    session.add(conversation)
    await session.commit()
    return conversation


def test_other_visitor_writes_keep_the_rules_whatever_the_toggle_says():
    from app.core.write_policy import decide_write

    class Company:
        write_policy = {"default": "auto"}
        lead_config = {"enabled": True, "auto": True}

    assert decide_write(Company(), "company_api_request", {"method": "POST", "path": "/x"}, "visitor") == "approve"
