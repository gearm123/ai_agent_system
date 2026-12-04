"""Accepting or rejecting the changes a run made."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.api.public_chat import _visible_message
from app.connectors import mock_company_api
from app.core.runner import WRITE_DONE
from app.db.models import ChangeRecord, CustomerConfig, Message, User
from app.db.repositories import save_customer, sync_agents
from app.staff.sessions import open_staff_session
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_write_policy import UPDATE, WRITE_PATHS, FakeApi, _api_agent, backend  # noqa: F401

CREATE = {"method": "POST", "path": "/leads", "body": {"name": "Noa"}}
DELETE = {"method": "DELETE", "path": "/leads/7"}
RULES = [{"match": {"tool": "company_api_request", "method": "DELETE"}, "decision": "auto"}]


async def _staff(application, user_id: str = "dana", company: str = "acme_test") -> dict:
    async with application.state.session_factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id=company, name=company, agents=["office-assistant"], sources=[])
        session.add(User(id=user_id, customer_id=company, name=user_id, role="admin", allowed_agents=[]))
        session.add(CustomerConfig(
            customer_id=company, write_policy={"default": "auto", "rules": RULES},
            company_api_write_paths=WRITE_PATHS, company_api_paths=["/leads"],
        ))
        await session.commit()
        token = await open_staff_session(session, user_id=user_id, customer_id=company, platform_admin=False)
    return {"X-Staff-Session": token}


async def _run(client, application, headers, *writes: dict) -> dict:
    """One chat turn that makes these writes. Returns the changes message."""
    application.state.agents["office-assistant"] = _api_agent()
    calls = [call_response("company_api_request", args, f"w{index}") for index, args in enumerate(writes)]
    application.state.gemini = FakeGemini([*calls, text_response("Done.")])
    created = await client.post("/staff/conversations", headers=headers, json={"agent_name": "office-assistant"})
    url = f"/staff/conversations/{created.json()['id']}/messages"
    sent = await client.post(url, headers=headers, json={"agent_name": "office-assistant", "message": "Do it"})
    assert sent.status_code == 200
    thread = (await client.get(url, headers=headers)).json()
    return next(row for row in thread["messages"] if row["type"] == "changes")


async def _statuses(application) -> list[str]:
    async with application.state.session_factory() as session:
        rows = (await session.execute(select(ChangeRecord).order_by(ChangeRecord.created_at))).scalars()
        return [row.status for row in rows]


async def _decide(client, headers, message: dict, verdict: str):
    return await client.post(f"/staff/changes/{message['id']}/{verdict}", headers=headers)


@pytest.mark.asyncio
async def test_reject_restores_the_values_from_before(api, backend):
    client, application = api
    headers = await _staff(application)
    second = {**UPDATE, "body": {"status": "won"}}
    message = await _run(client, application, headers, UPDATE, second)
    done = await _decide(client, headers, message, "reject")
    assert done.status_code == 200
    assert backend.lead["status"] == "new"  # newest first, back to the start
    assert [item["outcome"] for item in done.json()["content"]["items"]] == ["reverted", "reverted"]
    assert done.json()["content"]["decision"] == "rejected"
    assert await _statuses(application) == ["reverted", "reverted"]
    assert (await _decide(client, headers, message, "accept")).status_code == 409
    async with application.state.session_factory() as session:
        stored = await session.get(Message, message["id"])
        assert [item["outcome"] for item in stored.content["items"]] == ["reverted", "reverted"]


@pytest.mark.asyncio
async def test_a_record_changed_since_is_not_overwritten(api, backend):
    client, application = api
    headers = await _staff(application)
    message = await _run(client, application, headers, UPDATE)
    backend.lead["status"] = "lost"
    writes = list(backend.writes)
    done = await _decide(client, headers, message, "reject")
    [item] = done.json()["content"]["items"]
    assert item["outcome"] == "conflict" and "status" in item["note"]
    assert backend.lead["status"] == "lost" and backend.writes == writes
    assert await _statuses(application) == ["revert_conflict"]


@pytest.mark.asyncio
async def test_a_create_is_deleted_and_an_irreversible_write_is_skipped(api, backend):
    client, application = api
    headers = await _staff(application)
    message = await _run(client, application, headers, CREATE, DELETE)
    assert [item["reversible"] for item in message["content"]["items"]] == [True, False]
    done = await _decide(client, headers, message, "reject")
    assert backend.writes == [("POST", "/leads"), ("DELETE", "/leads/7"), ("DELETE", "/leads/213")]
    assert [item["outcome"] for item in done.json()["content"]["items"]] == ["reverted", "cant_undo"]
    assert await _statuses(application) == ["reverted", "applied"]


@pytest.mark.asyncio
async def test_accept_only_marks(api, backend):
    client, application = api
    headers = await _staff(application)
    message = await _run(client, application, headers, UPDATE)
    writes = list(backend.writes)
    other = await _staff(application, "omar", "beta_test")
    assert (await _decide(client, other, message, "reject")).status_code == 404
    keyed = await client.post(f"/staff/changes/{message['id']}/accept", headers={"X-API-Key": "test-key"})
    assert keyed.status_code in {401, 403}
    done = await _decide(client, headers, message, "accept")
    assert done.json()["content"]["decision"] == "accepted"
    assert backend.writes == writes and backend.lead["status"] == "contacted"
    assert await _statuses(application) == ["accepted"]


@pytest.mark.asyncio
async def test_the_model_is_told_about_the_decision_on_the_next_turn(api, backend):
    client, application = api
    headers = await _staff(application)
    message = await _run(client, application, headers, UPDATE, DELETE)
    await _decide(client, headers, message, "reject")
    async with application.state.session_factory() as session:
        card = await session.get(Message, message["id"])
        conversation_id = card.conversation_id
        event = (await session.execute(
            select(Message).where(Message.conversation_id == conversation_id).order_by(Message.seq.desc()).limit(1)
        )).scalar_one()
    text = "User rejected the changes: lead 7: deleted (can't be undone, it stays applied); lead 212 status reverted to new"
    assert (event.role, event.type, event.content["text"]) == ("user", "event", text)
    assert _visible_message(event) is None  # never in the website widget
    application.state.gemini = FakeGemini([text_response("Understood.")])
    sent = await client.post(
        f"/staff/conversations/{conversation_id}/messages",
        headers=headers,
        json={"agent_name": "office-assistant", "message": "What happened?"},
    )
    assert sent.status_code == 200
    assert "lead 212 status reverted to new" in str(application.state.gemini.calls[0])


@pytest.mark.asyncio
async def test_the_demo_leads_can_be_changed_and_reverted(api, monkeypatch):
    monkeypatch.setattr(mock_company_api, "_LEADS", {212: {"id": 212, "name": "Noa", "email": "", "status": "new"}})
    client, application = api
    headers = await _staff(application)
    async with application.state.session_factory() as session:
        (await session.get(CustomerConfig, "acme_test")).company_api_mode = "mock"
        await session.commit()
    message = await _run(client, application, headers, UPDATE, CREATE)
    assert message["content"]["text"] == "lead 212: status new → contacted\nlead 213: created"
    done = await _decide(client, headers, message, "reject")
    assert [item["outcome"] for item in done.json()["content"]["items"]] == ["reverted", "reverted"]
    assert mock_company_api._LEADS == {212: {"id": 212, "name": "Noa", "email": "", "status": "new"}}


@pytest.mark.asyncio
async def test_an_executed_write_says_so_and_accepting_it_reports_created(api, backend):
    client, application = api
    headers = await _staff(application)
    message = await _run(client, application, headers, CREATE)
    await _decide(client, headers, message, "accept")
    async with application.state.session_factory() as session:
        rows = list((await session.execute(select(Message).order_by(Message.seq))).scalars())
    result = next(row.content["result"] for row in rows if row.type == "function_response")
    assert result["write_status"] == WRITE_DONE and result["id"] == 213
    assert rows[-1].content["text"] == "User accepted the changes: lead 213: created"
    async with application.state.session_factory() as session:
        assert "write_status" not in (await session.execute(select(ChangeRecord))).scalar_one().after
