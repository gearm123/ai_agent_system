"""A company key cannot read or change another company's data."""

import pytest

from tests.fakes import FakeGemini, text_response


async def _company(client, customer_id: str, name: str) -> dict:
    saved = await client.put(
        f"/customers/{customer_id}",
        headers={"X-API-Key": "test-key"},
        json={"name": name, "agents": ["office-assistant"], "sources": ["uploads"]},
    )
    assert saved.status_code == 200
    created = await client.post(
        f"/customers/{customer_id}/keys",
        headers={"X-API-Key": "test-key"},
        json={"user_id": f"user-{customer_id}"},
    )
    assert created.status_code == 200
    return {"X-API-Key": created.json()["key"]}


@pytest.mark.asyncio
async def test_company_b_cannot_reach_company_a(api):
    client, application = api
    application.state.gemini = FakeGemini([text_response("Acme only.")])
    acme = await _company(client, "acme_iso", "Acme")
    beta = await _company(client, "beta_iso", "Beta")
    chat = await client.post(
        "/agents/office-assistant/chat",
        headers=acme,
        json={"customer_id": "acme_iso", "user_id": "user-acme_iso", "message": "Hello from Acme"},
    )
    assert chat.status_code == 200
    conversation_id = chat.json()["conversation_id"]
    run_id = chat.json()["run_id"]
    denied = [
        client.get("/agents/office-assistant/conversations", headers=beta, params={"customer_id": "acme_iso"}),
        client.get(f"/conversations/{conversation_id}/messages", headers=beta),
        client.get("/agents/office-assistant/notes", headers=beta, params={"customer_id": "acme_iso"}),
        client.get("/approvals", headers=beta, params={"customer_id": "acme_iso"}),
        client.get(f"/runs/{run_id}", headers=beta),
        client.get("/widgets", headers=beta, params={"company_id": "acme_iso"}),
        client.get("/customers/acme_iso", headers=beta),
        client.get("/customers/acme_iso/sync", headers=beta),
        client.get("/customers/acme_iso/connections", headers=beta),
    ]
    responses = []
    for call in denied:
        responses.append(await call)
    for response in responses:
        assert response.status_code in {401, 403, 404}, response.text
        assert "Hello from Acme" not in response.text
    inbox = await client.get("/inbox", headers=beta)
    assert inbox.status_code in {200, 403}
    if inbox.status_code == 200:
        assert conversation_id not in inbox.text
    server_chat = await client.post(
        "/agents/office-assistant/chat",
        headers={"X-API-Key": "test-key"},
        json={"customer_id": "acme_iso", "user_id": "user-acme_iso", "message": "Admin should not chat"},
    )
    assert server_chat.status_code == 403
    own = await client.get(
        "/agents/office-assistant/conversations",
        headers=acme,
        params={"customer_id": "acme_iso"},
    )
    assert own.status_code == 200
    assert own.json()[0]["id"] == conversation_id
