"""Approved mail goes out through Gmail when that login can send, otherwise SMTP."""

import pytest
from sqlalchemy import select

from app.core.types import AgentPermissions, ToolContext
from app.core.approvals import publish_approval_event
from app.db.models import Approval, Conversation, Customer, CustomerConnection, Message, Notification
from app.queue.handlers import _approval_notice
from app.queue.jobs import EXECUTE_APPROVAL, enqueue
from app.tools.email_tools import NO_SEND_METHOD, RECONNECT_TO_SEND, email_send
from app.worker import process_available
from tests.conftest import make_settings
from tests.test_worker import _ctx


def _tool(session, settings, customer_id: str = "co") -> ToolContext:
    return ToolContext(
        agent_name="email-triage",
        customer_id=customer_id,
        user_id="gil",
        conversation_id="c",
        run_id="r",
        settings=settings,
        session=session,
        permissions=AgentPermissions(),
        context={},
        delegation_depth=0,
        gemini=None,
        registry=None,
        agents={},
    )


@pytest.mark.asyncio
async def test_gmail_is_used_when_the_connection_can_send(session, monkeypatch):
    session.add(Customer(id="co", name="Co"))
    session.add(
        CustomerConnection(
            customer_id="co",
            platform="google",
            refresh_token="token",
            scopes="openid https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send",
        )
    )
    await session.commit()
    called = {}

    def fake_send(self, *, to, subject, body, cc=None):
        called["to"] = to
        return {"status": "sent", "to": to, "subject": subject}

    monkeypatch.setattr("app.tools.email_tools.GmailClient.send", fake_send)
    result = await email_send(
        _tool(session, make_settings(smtp_host="smtp.example.com", smtp_from="from@example.com")),
        to="gearm1234@gmail.com",
        subject="Note",
        body="Hello",
    )
    assert result["method"] == "gmail"
    assert called["to"] == "gearm1234@gmail.com"


@pytest.mark.asyncio
async def test_a_connection_without_send_does_not_call_gmail(session, monkeypatch):
    session.add(Customer(id="co", name="Co"))
    session.add(
        CustomerConnection(
            customer_id="co",
            platform="google",
            refresh_token="token",
            scopes="openid https://www.googleapis.com/auth/gmail.readonly",
        )
    )
    await session.commit()
    called = {"gmail": 0, "smtp": 0}

    def fake_gmail(self, *, to, subject, body, cc=None):
        called["gmail"] += 1
        return {"status": "sent", "to": to}

    def fake_smtp(self, *, to, subject, body, cc=None):
        called["smtp"] += 1
        return {"status": "sent", "to": to}

    monkeypatch.setattr("app.tools.email_tools.GmailClient.send", fake_gmail)
    monkeypatch.setattr("app.tools.email_tools.MailClient.send", fake_smtp)
    result = await email_send(
        _tool(session, make_settings(smtp_host="smtp.example.com", smtp_from="from@example.com")),
        to="gearm1234@gmail.com",
        subject="Note",
        body="Hello",
    )
    assert result == {"error": RECONNECT_TO_SEND}
    assert called == {"gmail": 0, "smtp": 0}


@pytest.mark.asyncio
async def test_smtp_is_used_only_when_google_is_not_connected(session, monkeypatch):
    session.add(Customer(id="co", name="Co"))
    await session.commit()

    def fake_smtp(self, *, to, subject, body, cc=None):
        return {"status": "sent", "to": to, "subject": subject}

    monkeypatch.setattr("app.tools.email_tools.MailClient.send", fake_smtp)
    smtp = await email_send(
        _tool(session, make_settings(smtp_host="smtp.example.com", smtp_from="from@example.com")),
        to="gearm1234@gmail.com",
        subject="Note",
        body="Hello",
    )
    assert smtp["method"] == "smtp"
    missing = await email_send(_tool(session, make_settings()), to="gearm1234@gmail.com", subject="Note", body="Hello")
    assert missing == {"error": NO_SEND_METHOD}


@pytest.mark.asyncio
async def test_reconnect_lets_the_same_approval_send_through_gmail(api, monkeypatch):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await client.put("/customers/plant", headers=admin, json={"name": "Plant", "agents": ["email-triage"]})
    calls = {"n": 0}

    def fake_send(self, *, to, subject, body, cc=None):
        calls["n"] += 1
        return {"status": "sent", "to": to, "subject": subject}

    monkeypatch.setattr("app.tools.email_tools.GmailClient.send", fake_send)
    factory = application.state.session_factory
    async with factory() as session:
        conversation = Conversation(
            customer_id="plant",
            agent_name="email-triage",
            user_id="gil",
            channel="web",
            status="open",
            trigger="chat",
        )
        session.add(conversation)
        session.add(
            CustomerConnection(
                customer_id="plant",
                platform="google",
                refresh_token="token",
                scopes="openid https://www.googleapis.com/auth/gmail.readonly",
                account_email="owner@plant.test",
            )
        )
        await session.commit()
        await session.refresh(conversation)
        approval = Approval(
            customer_id="plant",
            agent_name="email-triage",
            conversation_id=conversation.id,
            action="email_send",
            payload={"args": {"to": "buyer@example.com", "subject": "Note", "body": "Hello"}, "_user_id": "gil"},
            summary="Send email to buyer@example.com with subject 'Note'.",
            status="approved",
        )
        session.add(approval)
        await session.commit()
        await enqueue(
            session,
            EXECUTE_APPROVAL,
            {"approval_id": approval.id, "decided_by": "gil"},
            customer_id="plant",
        )
        approval_id = approval.id
        conversation_id = conversation.id

    await process_available(factory, _ctx(application))
    async with factory() as session:
        failed = await session.get(Approval, approval_id)
        assert failed.status == "failed"
        assert failed.result["error"] == RECONNECT_TO_SEND
        assert calls["n"] == 0
        notice = _approval_notice(failed)
        assert notice == f"The email to buyer@example.com could not be sent: {RECONNECT_TO_SEND}"
        messages = list(
            (await session.execute(select(Message).where(Message.conversation_id == conversation_id))).scalars()
        )
        assert any((row.content or {}).get("text") == notice and row.type == "event" for row in messages)
        connection = await session.get(CustomerConnection, ("plant", "google"))
        connection.scopes = "openid https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send"
        failed.status = "approved"
        failed.result = None
        await enqueue(
            session,
            EXECUTE_APPROVAL,
            {"approval_id": failed.id, "decided_by": "gil"},
            customer_id="plant",
        )

    await process_available(factory, _ctx(application))
    async with factory() as session:
        finished = await session.get(Approval, approval_id)
        assert finished.status == "executed"
        assert finished.result["method"] == "gmail"
        assert finished.id == approval_id
        assert calls["n"] == 1
        messages = list(
            (await session.execute(select(Message).where(Message.conversation_id == conversation_id))).scalars()
        )
        assert any("The email was sent." in str((row.content or {}).get("text") or "") for row in messages)
        ids = list((await session.execute(select(Approval.id).where(Approval.customer_id == "plant"))).scalars())
        assert ids == [approval_id]


@pytest.mark.asyncio
async def test_a_delegated_approval_is_written_to_the_parent(api):
    client, application = api
    await client.put(
        "/customers/plant",
        headers={"X-API-Key": "test-key"},
        json={"name": "Plant", "agents": ["email-triage", "orchestrator"]},
    )
    factory = application.state.session_factory
    async with factory() as session:
        parent = Conversation(
            customer_id="plant",
            agent_name="orchestrator",
            user_id="gil",
            channel="web",
            status="open",
            trigger="chat",
        )
        child = Conversation(
            customer_id="plant",
            agent_name="email-triage",
            user_id="gil",
            channel="web",
            status="open",
            trigger="delegation",
        )
        session.add(parent)
        session.add(child)
        await session.commit()
        child.parent_conversation_id = parent.id
        approval = Approval(
            customer_id="plant",
            agent_name="email-triage",
            conversation_id=child.id,
            parent_conversation_id=parent.id,
            action="mark_done",
            payload={"args": {}, "_user_id": "gil"},
            summary="Mark the note done.",
            status="approved",
        )
        session.add(approval)
        await session.commit()
        await publish_approval_event(
            session,
            approval,
            text="Mark the note done. Status: approved.",
            template="approval_finished",
            data={"summary": approval.summary, "status": "approved"},
        )
        await enqueue(
            session,
            EXECUTE_APPROVAL,
            {"approval_id": approval.id, "decided_by": "gil"},
            customer_id="plant",
        )
        parent_id = parent.id
        child_id = child.id

    await process_available(factory, _ctx(application))
    async with factory() as session:
        for conversation_id in (child_id, parent_id):
            messages = list(
                (await session.execute(select(Message).where(Message.conversation_id == conversation_id))).scalars()
            )
            texts = [str((row.content or {}).get("text") or "") for row in messages if row.type == "event"]
            assert any("Status: approved." in text for text in texts)
            assert any("Status: executed." in text for text in texts)
        notes = list((await session.execute(select(Notification).where(Notification.user_id == "gil"))).scalars())
        assert notes
        assert all(row.conversation_id == parent_id for row in notes)
