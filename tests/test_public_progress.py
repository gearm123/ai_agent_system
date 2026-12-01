"""The public progress endpoint gives a visitor one generic word, never a tool name, argument or source."""

from __future__ import annotations

import pytest

from app.db.repositories import add_message


@pytest.mark.asyncio
async def test_public_progress_has_no_tool_names_or_arguments(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await client.put("/customers/plant", headers=admin, json={"name": "Plant", "agents": ["office-assistant"]})
    created = await client.post("/widgets", headers=admin, json={"company_id": "plant", "agent_name": "office-assistant"})
    key = created.json()["public_key"]
    started = await client.post(f"/public/widgets/{key}/session", json={})
    visitor = {"X-Widget-Key": key, "X-Session-Token": started.json()["token"]}
    chat = await client.post("/public/conversations", headers=visitor, json={})
    conversation_id = chat.json()["id"]

    async with application.state.session_factory() as session:
        await add_message(session, conversation_id=conversation_id, run_id=None, role="user", type="text", content={"text": "Hi"})
        await add_message(
            session,
            conversation_id=conversation_id,
            run_id=None,
            role="model",
            type="function_call",
            content={"id": "c1", "name": "search_knowledge_gmail", "args": {"query": "secret invoice 4411"}},
        )

    response = await client.get(f"/public/conversations/{conversation_id}/progress", headers=visitor)
    assert response.status_code == 200
    assert response.json() == {"step": "searching"}
    for leaked in ("search_knowledge", "gmail", "secret", "4411"):
        assert leaked not in response.text

    other = await client.post(f"/public/widgets/{key}/session", json={})
    stranger = {"X-Widget-Key": key, "X-Session-Token": other.json()["token"]}
    denied = await client.get(f"/public/conversations/{conversation_id}/progress", headers=stranger)
    assert denied.status_code in {401, 404}
