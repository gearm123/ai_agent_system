import os

import pytest
from sqlalchemy import select

from app.db.models import Agent
from tests.fakes import FakeGemini, text_response


async def _company(client, headers, customer_id: str, agents: list[str]) -> None:
    saved = await client.put(
        f"/customers/{customer_id}",
        headers=headers,
        json={"name": customer_id, "agents": agents},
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


@pytest.mark.asyncio
async def test_health_is_open_and_agents_require_the_key(api):
    client, _application = api
    health = await client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    blocked = await client.get("/agents")
    assert blocked.status_code == 401
    listed = await client.get("/agents", headers={"X-API-Key": "test-key"})
    assert listed.status_code == 200
    names = {row["name"] for row in listed.json()}
    assert len(names) == 14
    assert "orchestrator" in names
    assert "invoice-clerk" in names
    assert "customer-support" in names
    async with _application.state.session_factory() as session:
        stored = list((await session.execute(select(Agent))).scalars().all())
    by_name = {row.name: row for row in stored}
    assert set(by_name) == names
    office = by_name["office-assistant"]
    assert office.model == "gemini-2.5-flash"
    assert office.max_steps == 8
    assert "get_order" in office.tools
    assert "save_note" in office.tools


@pytest.mark.asyncio
async def test_chat_notes_and_messages(api):
    client, application = api
    headers = {"X-API-Key": "test-key"}
    application.state.gemini = FakeGemini([text_response("Order ORD-2401 is shipped.")])
    await _company(client, headers, "plant", ["office-assistant", "collections"])
    dana = await _key(client, "plant", "dana")
    refused = await client.post(
        "/agents/office-assistant/chat",
        headers=headers,
        json={"customer_id": "plant", "user_id": "dana", "message": "Where is the Haifa order?"},
    )
    assert refused.status_code == 403
    response = await client.post(
        "/agents/office-assistant/chat",
        headers=dana,
        json={"customer_id": "plant", "user_id": "dana", "message": "Where is the Haifa order?"},
    )
    assert response.status_code == 200
    body = response.json()
    assert "ORD-2401" in body["reply"]
    messages = await client.get(f"/conversations/{body['conversation_id']}/messages", headers=dana)
    assert messages.status_code == 200
    assert messages.json()[0]["content"]["text"] == "Where is the Haifa order?"
    created = await client.post(
        "/agents/office-assistant/notes",
        headers=dana,
        json={"customer_id": "plant", "content": "Haifa Metals prefers morning deliveries.", "user_id": "dana"},
    )
    assert created.status_code == 200
    note_id = created.json()["id"]
    corrected = await client.patch(
        f"/agents/office-assistant/notes/{note_id}",
        headers=dana,
        json={"customer_id": "plant", "content": "Haifa Metals prefers afternoon deliveries."},
    )
    assert corrected.status_code == 200
    assert corrected.json()["content"] == "Haifa Metals prefers afternoon deliveries."
    assert corrected.json()["agent_name"] == "office-assistant"
    wrong_agent = await client.patch(
        f"/agents/collections/notes/{note_id}",
        headers=dana,
        json={"customer_id": "plant", "content": "This note belongs to another agent."},
    )
    assert wrong_agent.status_code == 404
    await _company(client, headers, "other-plant", ["office-assistant"])
    hidden = await client.get(
        "/agents/office-assistant/notes?customer_id=other-plant",
        headers=dana,
    )
    assert hidden.status_code == 403
    other = await _key(client, "other-plant", "dana")
    blocked = await client.post(
        "/agents/collections/chat",
        headers=other,
        json={"customer_id": "other-plant", "user_id": "dana", "message": "Send a reminder."},
    )
    assert blocked.status_code == 404
    deleted = await client.delete(f"/notes/{note_id}?customer_id=plant", headers=dana)
    assert deleted.status_code == 204


@pytest.mark.asyncio
async def test_chat_approval_can_be_approved(api):
    client, application = api
    headers = {"X-API-Key": "test-key"}
    called = {"n": 0}

    async def send(ctx, to: str, subject: str, body: str, cc: str | None = None):
        called["n"] += 1
        return {"status": "sent", "to": to}

    await _company(client, headers, "plant", ["collections"])
    await client.put("/customers/plant/users/dana", headers=headers, json={"name": "Dana", "role": "staff"})
    await client.put("/customers/plant/users/mina", headers=headers, json={"name": "Mina", "role": "manager"})
    policy = await client.post(
        "/customers/plant/approval-policies",
        headers=headers,
        json={"action": "email_send", "approver_role": "manager", "conditions": {"sensitive": True}},
    )
    assert policy.status_code == 200
    dana = await _key(client, "plant", "dana")
    mina = await _key(client, "plant", "mina")
    application.state.registry.get("email_send").implementation = send
    from tests.fakes import call_response

    application.state.gemini = FakeGemini(
        [
            call_response(
                "email_send",
                {"to": "buyer@example.com", "subject": "Payment", "body": "Please pay invoice INV-7001."},
                "mail-1",
            ),
            text_response("The email is waiting for approval."),
        ]
    )
    response = await client.post(
        "/agents/collections/chat",
        headers=dana,
        json={"customer_id": "plant", "user_id": "dana", "message": "Send a reminder to the buyer."},
    )
    assert response.status_code == 200
    approval_id = response.json()["pending_approvals"][0]
    assert called["n"] == 0
    denied = await client.post(
        f"/approvals/{approval_id}/approve",
        headers=dana,
        json={"customer_id": "plant", "decided_by": "dana"},
    )
    assert denied.status_code == 403
    promoted = await client.put(
        "/customers/plant/users/dana",
        headers=headers,
        json={"name": "Dana", "role": "manager"},
    )
    assert promoted.status_code == 200
    own = await client.post(
        f"/approvals/{approval_id}/approve",
        headers=dana,
        json={"customer_id": "plant"},
    )
    assert own.status_code == 403
    assert "own request" in own.json()["detail"]
    approved = await client.post(
        f"/approvals/{approval_id}/approve",
        headers=mina,
        json={"customer_id": "plant"},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert called["n"] == 0
    from app.queue.handlers import WorkerContext
    from app.worker import process_available

    await process_available(
        application.state.session_factory,
        WorkerContext(
            settings=application.state.settings,
            registry=application.state.registry,
            gemini=application.state.gemini,
            agents=application.state.agents,
            worker_id="test",
        ),
    )
    finished = await client.get(f"/approvals/{approval_id}", headers=dana)
    assert finished.status_code == 200
    assert finished.json()["status"] == "executed"
    assert finished.json()["decided_by"] == "mina"
    assert called["n"] == 1
    run_id = response.json()["run_id"]
    run = await client.get(f"/runs/{run_id}", headers=dana)
    assert run.status_code == 200
    assert run.json()["step_log"][0]["name"] == "email_send"


@pytest.mark.skipif(not os.getenv("GEMINI_API_KEY"), reason="GEMINI_API_KEY is not set")
@pytest.mark.asyncio
async def test_live_office_assistant_smoke(api):
    client, application = api
    from app.llm.gemini_client import GeminiClient

    application.state.gemini = GeminiClient(application.state.settings)
    await _company(client, {"X-API-Key": "test-key"}, "plant", ["office-assistant"])
    response = await client.post(
        "/agents/office-assistant/chat",
        headers=await _key(client, "plant", "smoke"),
        json={
            "customer_id": "plant",
            "user_id": "smoke",
            "message": "How many open purchase orders are there? Use the company tools.",
        },
    )
    assert response.status_code == 200
    assert response.json()["reply"]
