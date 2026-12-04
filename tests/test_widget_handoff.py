"""A widget can hand off to the team as before, or notify a person by email and keep the agent on the chat."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.api.public_chat import _visible_message
from app.core.types import AgentPermissions, ToolContext
from app.db.models import AgentRun, Contact, ContactSession, Conversation, Job, Message, Widget, utcnow
from app.db.repositories import create_conversation
from app.queue.handlers import WorkerContext, dispatch
from app.tools.handoff import escalate_to_human
from tests.conftest import make_settings
from tests.support.factory import seed_companies


async def _chat(session, *, mode: str, email: str = "desk@acme.test"):
    await seed_companies(session)
    contact = Contact(company_id="acme_test", name="", is_guest=True)
    session.add(contact)
    widget = Widget(
        company_id="acme_test",
        public_key="wk_test",
        agent_name="customer-support",
        allowed_origins=[],
        branding={},
        greeting="",
        language="en",
        allow_guests=True,
        identity_secret_enc="",
        active=True,
        handoff_mode=mode,
        handoff_email=email,
    )
    session.add(widget)
    await session.flush()
    visit = ContactSession(
        token_hash="hash", contact_id=contact.id, widget_id=widget.id, expires_at=utcnow() + timedelta(days=1)
    )
    session.add(visit)
    await session.flush()
    conversation = await create_conversation(
        session, customer_id="acme_test", agent_name="customer-support", user_id=None, trigger="chat", title=None
    )
    conversation.contact_id = contact.id
    conversation.contact_session_id = visit.id
    session.add(AgentRun(id="run", customer_id="acme_test", agent_name="customer-support", conversation_id=conversation.id, trigger="chat"))
    await session.commit()
    return conversation


def _ctx(session, conversation, settings) -> ToolContext:
    return ToolContext(
        agent_name="customer-support",
        customer_id="acme_test",
        user_id=None,
        conversation_id=conversation.id,
        run_id="run",
        settings=settings,
        session=session,
        permissions=AgentPermissions(),
        context={},
        delegation_depth=0,
        gemini=None,
        registry=None,
        agents={},
    )


async def run_queued_email(session, settings) -> None:
    job = (await session.execute(select(Job).where(Job.kind == "notify"))).scalar_one()
    ctx = WorkerContext(settings=settings, registry=None, gemini=None, agents={}, worker_id="test")
    await dispatch(session, job, ctx)


@pytest.fixture
def sent(monkeypatch):
    mails: list[dict] = []

    async def fake_send(settings, to, body, data):
        mails.append({"to": to, "body": body, "subject": data.get("subject")})

    monkeypatch.setattr("app.queue.handlers.send_email", fake_send)
    return mails


@pytest.mark.asyncio
async def test_notify_mode_sends_the_email_and_keeps_the_agent(session, sent):
    conversation = await _chat(session, mode="notify")
    settings = make_settings(smtp_host="smtp.test", smtp_from="bot@acme.test")
    result = await escalate_to_human(
        _ctx(session, conversation, settings),
        reason="wants a quote call",
        summary="Asked for a price on 200 valves.",
        visitor_name="Dana Visitor",
        visitor_contact="dana@example.com",
    )
    assert result["status"] == "notified"
    assert sent == []  # queued for the worker, not sent in the request
    await run_queued_email(session, settings)
    assert len(sent) == 1
    assert sent[0]["to"] == "desk@acme.test"
    for part in ("Dana Visitor", "dana@example.com", "wants a quote call", "200 valves", conversation.id):
        assert part in sent[0]["body"]
    await session.refresh(conversation)
    assert conversation.handled_by == "agent"
    events = list(
        (await session.execute(select(Message).where(Message.conversation_id == conversation.id, Message.type == "event"))).scalars()
    )
    assert [row.content["text"] for row in events] == ["Notified the team: wants a quote call"]
    assert _visible_message(events[0]) is None


@pytest.mark.asyncio
async def test_notify_mode_asks_for_name_and_contact_first(session, sent):
    conversation = await _chat(session, mode="notify")
    settings = make_settings(smtp_host="smtp.test", smtp_from="bot@acme.test")
    result = await escalate_to_human(
        _ctx(session, conversation, settings), reason="quote", summary="Wants a price.", visitor_name="Dana"
    )
    assert "error" in result and "name" in result["error"]
    assert sent == []
    await session.refresh(conversation)
    assert conversation.handled_by == "agent"
    assert conversation.escalated_at is None


@pytest.mark.asyncio
async def test_team_mode_still_passes_the_conversation_to_the_team(session, sent):
    conversation = await _chat(session, mode="team")
    result = await escalate_to_human(
        _ctx(session, conversation, make_settings()), reason="refund", summary="Wants a refund."
    )
    assert result["status"] == "handed_off"
    assert sent == []
    await session.refresh(conversation)
    assert conversation.handled_by == "human"
    assert conversation.escalation_reason == "refund"
