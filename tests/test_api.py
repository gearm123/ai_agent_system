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
    assert len(names) == 10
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
    response = await client.post(
        "/agents/office-assistant/chat",
        headers=headers,
        json={"customer_id": "plant", "user_id": "dana", "message": "Where is the Haifa order?"},
    )
    assert response.status_code == 200
    body = response.json()
    assert "ORD-2401" in body["reply"]
    messages = await client.get(f"/conversations/{body['conversation_id']}/messages", headers=headers)
    assert messages.status_code == 200
    assert messages.json()[0]["content"]["text"] == "Where is the Haifa order?"
    created = await client.post(
        "/agents/office-assistant/notes",
        headers=headers,
        json={"customer_id": "plant", "content": "Haifa Metals prefers morning deliveries.", "user_id": "dana"},
    )
    assert created.status_code == 200
    note_id = created.json()["id"]
    corrected = await client.patch(
        f"/agents/office-assistant/notes/{note_id}",
        headers=headers,
        json={"customer_id": "plant", "content": "Haifa Metals prefers afternoon deliveries."},
    )
    assert corrected.status_code == 200
    assert corrected.json()["content"] == "Haifa Metals prefers afternoon deliveries."
    assert corrected.json()["agent_name"] == "office-assistant"
    wrong_agent = await client.patch(
        f"/agents/collections/notes/{note_id}",
        headers=headers,
        json={"customer_id": "plant", "content": "This note belongs to another agent."},
    )
    assert wrong_agent.status_code == 404
    await _company(client, headers, "other-plant", ["office-assistant"])
    hidden = await client.get(
        "/agents/office-assistant/notes?customer_id=other-plant",
        headers=headers,
    )
    assert hidden.status_code == 200
    assert hidden.json() == []
    blocked = await client.post(
        "/agents/collections/chat",
        headers=headers,
        json={"customer_id": "other-plant", "user_id": "dana", "message": "Send a reminder."},
    )
    assert blocked.status_code == 404
    deleted = await client.delete(f"/notes/{note_id}?customer_id=plant", headers=headers)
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
        headers=headers,
        json={"customer_id": "plant", "user_id": "dana", "message": "Send a reminder to the buyer."},
    )
    assert response.status_code == 200
    approval_id = response.json()["pending_approvals"][0]
    assert called["n"] == 0
    approved = await client.post(
        f"/approvals/{approval_id}/approve",
        headers=headers,
        json={"customer_id": "plant", "decided_by": "dana"},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "executed"
    assert called["n"] == 1
    run_id = response.json()["run_id"]
    run = await client.get(f"/runs/{run_id}", headers=headers)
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
        headers={"X-API-Key": "test-key"},
        json={
            "customer_id": "plant",
            "user_id": "smoke",
            "message": "How many open purchase orders are there? Use the company tools.",
        },
    )
    assert response.status_code == 200
    assert response.json()["reply"]
