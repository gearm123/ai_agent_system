"""Human handoff: the agent stops, and a person in the same company can answer."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.handoff import HANDOFF_REPLY, message_asks_for_a_person, remind_unclaimed_handoffs
from app.core.registry import Registry, ToolSpec
from app.core.runner import run_agent
from app.db.models import Conversation, Message, Notification, Reminder, User, utcnow
from app.queue.jobs import RESUME_RUN, enqueue
from app.tools.handoff import register as register_handoff
from app.worker import process_available
from tests.conftest import make_settings
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_runner import agent_with
from tests.test_worker import _ctx

pytestmark = pytest.mark.parents("plant")


def test_keyword_detector_matches_the_handoff_phrases():
    assert message_asks_for_a_person("I want to talk to someone")
    assert message_asks_for_a_person("Can I speak to a human?")
    assert message_asks_for_a_person("Please get me a representative")
    assert message_asks_for_a_person("אני רוצה נציג")
    assert not message_asks_for_a_person("Where is order ORD-2401?")
    assert not message_asks_for_a_person("What is the human resources policy?")


async def _support(session, user_id: str = "dana", role: str = "support", name: str = "Dana") -> None:
    session.add(User(id=user_id, customer_id="plant", name=name, role=role, allowed_agents=[]))
    await session.commit()


@pytest.mark.asyncio
async def test_keyword_escalation_skips_gemini_and_notifies_support(session):
    await _support(session)
    gemini = FakeGemini([text_response("This must not be sent.")])
    result = await run_agent(
        session=session,
        agent=agent_with("get_current_datetime"),
        settings=make_settings(),
        registry=Registry(),
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="buyer",
        message="I want to talk to someone",
        task=None,
        context=None,
        trigger="chat",
    )
    assert gemini.calls == []
    assert result.status == "with_human"
    assert result.handled_by == "human"
    assert result.reply == HANDOFF_REPLY
    conversation = await session.get(Conversation, result.conversation_id)
    assert conversation.handled_by == "human"
    assert conversation.escalation_reason == "customer asked for a person"
    assert conversation.assigned_to is None
    assert conversation.escalated_at is not None
    messages = list((await session.execute(select(Message).order_by(Message.seq))).scalars())
    assert any(
        row.role == "user" and row.type == "event" and row.content["text"] == "Passed to the team: customer asked for a person"
        for row in messages
    )
    notes = list((await session.execute(select(Notification))).scalars())
    assert any(row.user_id == "dana" and row.channel == "in_app" and row.template == "escalation" for row in notes)


@pytest.mark.asyncio
async def test_tool_escalation_stops_before_another_gemini_call(session):
    await _support(session)
    registry = Registry()
    register_handoff(registry)
    gemini = FakeGemini(
        [
            call_response("escalate_to_human", {"reason": "refund", "summary": "Customer wants a refund."}, "c1"),
            text_response("This must not be sent."),
        ]
    )
    result = await run_agent(
        session=session,
        agent=agent_with("escalate_to_human"),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="buyer",
        message="I want my money back",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 1
    assert result.handled_by == "human"
    assert result.reply == HANDOFF_REPLY
    conversation = await session.get(Conversation, result.conversation_id)
    assert conversation.escalation_reason == "refund"
    assert conversation.escalation_summary == "Customer wants a refund."
    notes = list((await session.execute(select(Notification))).scalars())
    assert any(row.user_id == "dana" and row.template == "escalation" for row in notes)


@pytest.mark.asyncio
async def test_repeated_tool_errors_escalate_without_another_gemini_call(session):
    await _support(session)
    registry = Registry()

    async def broken(ctx):
        return {"error": "not found"}

    registry.register(
        ToolSpec(
            name="broken_lookup",
            description="lookup",
            parameters={"type": "object", "properties": {}},
            implementation=broken,
        )
    )
    gemini = FakeGemini(
        [
            call_response("broken_lookup", {}, "e1"),
            call_response("broken_lookup", {}, "e2"),
            text_response("This must not be sent."),
        ]
    )
    result = await run_agent(
        session=session,
        agent=agent_with("broken_lookup", max_steps=6),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="buyer",
        message="Find the missing invoice",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 2
    assert result.status == "with_human"
    assert result.handled_by == "human"
    assert result.reply == HANDOFF_REPLY


@pytest.mark.asyncio
async def test_message_during_handoff_is_saved_and_does_not_call_gemini(session):
    await _support(session)
    settings = make_settings()
    registry = Registry()
    gemini = FakeGemini([])
    first = await run_agent(
        session=session,
        agent=agent_with(),
        settings=settings,
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="buyer",
        message="representative please",
        task=None,
        context=None,
        trigger="chat",
    )
    conversation = await session.get(Conversation, first.conversation_id)
    conversation.assigned_to = "dana"
    await session.commit()
    second = await run_agent(
        session=session,
        agent=agent_with(),
        settings=settings,
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=first.conversation_id,
        customer_id="plant",
        user_id="buyer",
        message="Are you there?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert gemini.calls == []
    assert second.status == "with_human"
    assert second.conversation_id == first.conversation_id
    saved = list(
        (
            await session.execute(
                select(Message).where(Message.conversation_id == first.conversation_id, Message.role == "user")
            )
        ).scalars()
    )
    assert any(row.type == "text" and row.content["text"] == "Are you there?" for row in saved)
    notes = list((await session.execute(select(Notification))).scalars())
    assert any(row.user_id == "dana" and row.template == "handoff_message" and "Are you there?" in row.body for row in notes)


@pytest.mark.asyncio
async def test_closed_conversation_starts_a_new_one_on_the_next_user_message(session):
    gemini = FakeGemini([text_response("Hello."), text_response("A new thread.")])
    settings = make_settings()
    first = await run_agent(
        session=session,
        agent=agent_with(),
        settings=settings,
        registry=Registry(),
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="buyer",
        message="Hello",
        task=None,
        context=None,
        trigger="chat",
    )
    conversation = await session.get(Conversation, first.conversation_id)
    conversation.handled_by = "closed"
    await session.commit()
    second = await run_agent(
        session=session,
        agent=agent_with(),
        settings=settings,
        registry=Registry(),
        gemini=gemini,
        agents={},
        conversation_id=first.conversation_id,
        customer_id="plant",
        user_id="buyer",
        message="I have another question",
        task=None,
        context=None,
        trigger="chat",
    )
    assert second.conversation_id != first.conversation_id
    assert second.handled_by == "agent"
    assert len(gemini.calls) == 2


@pytest.mark.asyncio
async def test_unclaimed_handoff_notifies_support_then_managers(session):
    await _support(session, "dana", "support", "Dana")
    await _support(session, "mina", "manager", "Mina")
    conversation = Conversation(
        customer_id="plant",
        agent_name="office-assistant",
        user_id="buyer",
        handled_by="human",
        escalation_reason="refund",
        escalation_summary="Wants a refund",
        escalated_at=utcnow() - timedelta(minutes=16),
    )
    session.add(conversation)
    await session.commit()
    settings = make_settings()
    await remind_unclaimed_handoffs(session, settings)
    await remind_unclaimed_handoffs(session, settings)
    notes = list((await session.execute(select(Notification))).scalars())
    support = [row for row in notes if row.template == "escalation_unclaimed"]
    assert support and all(row.user_id == "dana" for row in support)
    assert not any(row.template == "escalation_managers" for row in notes)
    conversation.escalated_at = utcnow() - timedelta(minutes=31)
    await session.commit()
    await remind_unclaimed_handoffs(session, settings)
    await remind_unclaimed_handoffs(session, settings)
    notes = list((await session.execute(select(Notification))).scalars())
    assert len([row for row in notes if row.template == "escalation_unclaimed"]) == len(support)
    managers = [row for row in notes if row.template == "escalation_managers"]
    assert managers and all(row.user_id == "mina" for row in managers)


async def _company(client, headers, customer_id: str) -> None:
    saved = await client.put(
        f"/customers/{customer_id}",
        headers=headers,
        json={"name": customer_id, "agents": ["office-assistant", "customer-support"]},
    )
    assert saved.status_code == 200


async def _key(client, customer_id: str, user_id: str) -> dict:
    created = await client.post(
        f"/customers/{customer_id}/keys",
        headers={"X-API-Key": "test-key"},
        json={"user_id": user_id},
    )
    assert created.status_code == 200
    return {"X-API-Key": created.json()["key"]}


async def _role(client, customer_id: str, user_id: str, name: str, role: str) -> None:
    saved = await client.put(
        f"/customers/{customer_id}/users/{user_id}",
        headers={"X-API-Key": "test-key"},
        json={"name": name, "role": role},
    )
    assert saved.status_code == 200


@pytest.mark.asyncio
async def test_staff_reply_is_in_the_user_thread_and_returns_to_the_agent(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await _company(client, admin, "plant")
    await _role(client, "plant", "dana", "Dana", "support")
    buyer = await _key(client, "plant", "buyer")
    dana = await _key(client, "plant", "dana")
    application.state.gemini = FakeGemini([])
    opened = await client.post(
        "/agents/customer-support/chat",
        headers=buyer,
        json={"customer_id": "plant", "user_id": "buyer", "message": "I need a human"},
    )
    assert opened.status_code == 200
    body = opened.json()
    assert body["handled_by"] == "human"
    assert body["reply"] == HANDOFF_REPLY
    assert application.state.gemini.calls == []
    conversation_id = body["conversation_id"]
    replied = await client.post(
        f"/conversations/{conversation_id}/reply",
        headers=dana,
        json={"text": "We'll check the refund."},
    )
    assert replied.status_code == 200
    assert replied.json()["role"] == "staff"
    assert replied.json()["author_id"] == "dana"
    seen = await client.get(f"/conversations/{conversation_id}/messages", headers=buyer)
    assert seen.status_code == 200
    staff = [row for row in seen.json() if row["role"] == "staff"]
    assert staff and staff[0]["content"]["text"] == "We'll check the refund."
    assert staff[0]["content"]["author_name"] == "Dana"
    returned = await client.post(f"/conversations/{conversation_id}/return-to-agent", headers=dana)
    assert returned.status_code == 200
    assert returned.json()["handled_by"] == "agent"
    application.state.gemini = FakeGemini([text_response("Dana already said the refund is being checked.")])
    followed = await client.post(
        "/agents/customer-support/chat",
        headers=buyer,
        json={
            "customer_id": "plant",
            "user_id": "buyer",
            "conversation_id": conversation_id,
            "message": "Any update?",
        },
    )
    assert followed.status_code == 200
    texts = [
        part.text
        for content in application.state.gemini.calls[0]["contents"]
        for part in content.parts
        if getattr(part, "text", None)
    ]
    assert "[Team member Dana]: We'll check the refund." in texts
    assert any(text.startswith("[System event] Passed to the team:") for text in texts)


@pytest.mark.asyncio
async def test_only_one_claim_succeeds_and_other_companies_cannot_see_it(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await _company(client, admin, "plant")
    await _company(client, admin, "other")
    await _role(client, "plant", "dana", "Dana", "support")
    await _role(client, "plant", "mina", "Mina", "manager")
    await _role(client, "plant", "clerk", "Clerk", "clerk")
    await _role(client, "other", "ada", "Ada", "support")
    buyer = await _key(client, "plant", "buyer")
    dana = await _key(client, "plant", "dana")
    mina = await _key(client, "plant", "mina")
    clerk = await _key(client, "plant", "clerk")
    ada = await _key(client, "other", "ada")
    application.state.gemini = FakeGemini([])
    opened = await client.post(
        "/agents/office-assistant/chat",
        headers=buyer,
        json={"customer_id": "plant", "user_id": "buyer", "message": "talk to someone"},
    )
    assert opened.status_code == 200
    conversation_id = opened.json()["conversation_id"]
    hidden = await client.get("/inbox", headers=ada)
    assert hidden.status_code == 200
    assert hidden.json() == []
    assert (await client.get(f"/conversations/{conversation_id}", headers=ada)).status_code == 404
    assert (await client.post(f"/conversations/{conversation_id}/claim", headers=ada)).status_code == 404
    assert (await client.get(f"/conversations/{conversation_id}", headers=clerk)).status_code == 404
    assert (await client.post(f"/conversations/{conversation_id}/claim", headers=clerk)).status_code == 403
    inbox = await client.get("/inbox", headers=dana)
    assert inbox.status_code == 200
    assert inbox.json()[0]["id"] == conversation_id
    assert inbox.json()[0]["escalation_reason"] == "customer asked for a person"
    assert "waiting_seconds" in inbox.json()[0]
    first, second = await asyncio.gather(
        client.post(f"/conversations/{conversation_id}/claim", headers=dana),
        client.post(f"/conversations/{conversation_id}/claim", headers=mina),
    )
    assert sorted([first.status_code, second.status_code]) == [200, 409]
    detail = await client.get(f"/conversations/{conversation_id}", headers=buyer)
    assert detail.status_code == 200
    events = [row["content"]["text"] for row in detail.json()["messages"] if row["type"] == "event"]
    assert any(text.startswith("Claimed by ") for text in events)


@pytest.mark.asyncio
async def test_resume_reminder_and_schedule_skip_a_human_conversation(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await _company(client, admin, "plant")
    await _role(client, "plant", "dana", "Dana", "support")
    buyer = await _key(client, "plant", "buyer")
    application.state.gemini = FakeGemini([])
    opened = await client.post(
        "/agents/office-assistant/chat",
        headers=buyer,
        json={"customer_id": "plant", "user_id": "buyer", "message": "נציג"},
    )
    assert opened.status_code == 200
    conversation_id = opened.json()["conversation_id"]
    async with application.state.session_factory() as session:
        resumed = await run_agent(
            session=session,
            agent=application.state.agents["office-assistant"],
            settings=application.state.settings,
            registry=application.state.registry,
            gemini=application.state.gemini,
            agents=application.state.agents,
            customer_id="plant",
            conversation_id=conversation_id,
            user_id="buyer",
            message="Reminder is due: check invoice INV-1",
            task=None,
            context=None,
            trigger="event",
        )
        assert resumed.status == "with_human"
        session.add(
            Reminder(
                customer_id="plant",
                agent_name="office-assistant",
                user_id="buyer",
                text="invoice INV-1",
                due_at=utcnow() - timedelta(minutes=5),
                status="pending",
            )
        )
        await session.commit()
    await process_available(application.state.session_factory, _ctx(application, application.state.gemini))
    async with application.state.session_factory() as session:
        await enqueue(
            session,
            RESUME_RUN,
            {
                "customer_id": "plant",
                "agent_name": "office-assistant",
                "conversation_id": conversation_id,
                "user_id": "buyer",
                "message": "Prepare the weekday morning briefing.",
            },
            customer_id="plant",
            max_attempts=1,
        )
    await process_available(application.state.session_factory, _ctx(application, application.state.gemini))
    assert application.state.gemini.calls == []
    async with application.state.session_factory() as session:
        messages = list(
            (
                await session.execute(select(Message).where(Message.conversation_id == conversation_id))
            ).scalars()
        )
        reminder = (await session.execute(select(Reminder))).scalar_one()
    assert reminder.status == "sent"
    bodies = [row.content.get("text") for row in messages]
    assert "Reminder is due: check invoice INV-1" in bodies
    assert "Prepare the weekday morning briefing." in bodies
