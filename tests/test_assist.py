"""The browser extension's call: one conversation per thread, behind a personal key."""

from __future__ import annotations

import base64

import pytest
from sqlalchemy import select

from app.companies.keys import issue_key
from app.db.models import Conversation, User
from app.db.repositories import save_customer
from tests.fakes import FakeGemini, text_response

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 32).decode()


@pytest.mark.asyncio
async def test_assist_reuses_a_thread_and_checks_the_key_and_agent(api):
    client, application = api
    application.state.gemini = FakeGemini([text_response("Try this."), text_response("Shorter.")])
    async with application.state.session_factory() as session:
        await save_customer(session, customer_id="mine", name="Mine", agents=["dating-coach"], sources=["uploads"])
        session.add(User(id="gil", customer_id="mine", name="Gil", role="admin", email="gil@mine.test", active=True, allowed_agents=[]))
        await session.commit()
        key = await issue_key(session, "mine", "gil")
    headers = {"X-API-Key": key}
    body = {"thread_key": "site.test/chat/1", "image_png_base64": PNG}
    first = await client.post("/assist", headers=headers, json=body)
    second = await client.post("/assist", headers=headers, json={"thread_key": body["thread_key"], "request": "Shorter"})
    assert first.status_code == 200 and first.json()["reply"] == "Try this."
    assert second.json()["conversation_id"] == first.json()["conversation_id"]
    assert application.state.gemini.calls[0]["contents"][-1].parts[0].text.startswith("Platform: site.test\nSuggest a reply")
    async with application.state.session_factory() as session:
        assert len(list((await session.execute(select(Conversation))).scalars())) == 1
    history = await client.get("/staff/conversations", headers=headers)
    assert [row["id"] for row in history.json()] == [first.json()["conversation_id"]]

    big = base64.b64encode(b"0" * (7 * 1024 * 1024 + 1)).decode()
    assert (await client.post("/assist", headers=headers, json={**body, "image_png_base64": big})).status_code == 413
    assert (await client.post("/assist", headers=headers, json={**body, "agent": "office-assistant"})).status_code == 403

    listed = await client.get("/staff/access-keys", headers=headers)
    assert (await client.delete(f"/staff/access-keys/{listed.json()[0]['id']}", headers=headers)).status_code == 200
    assert (await client.post("/assist", headers=headers, json=body)).status_code == 401


@pytest.mark.asyncio
async def test_a_personal_key_may_only_call_assist(api):
    client, application = api
    application.state.gemini = FakeGemini([text_response("Try this.")])
    async with application.state.session_factory() as session:
        await save_customer(session, customer_id="mine", name="Mine", agents=["dating-coach"], sources=["uploads"])
        session.add(User(id="gil", customer_id="mine", name="Gil", role="admin", email="gil@mine.test", active=True, allowed_agents=[]))
        await session.commit()
        company = {"X-API-Key": await issue_key(session, "mine", "gil")}
    created = await client.post("/staff/access-keys", headers=company)
    personal = {"X-API-Key": created.json()["key"]}
    assert (await client.post("/assist", headers=personal, json={"thread_key": "site.test/chat/1"})).status_code == 200
    for method, path in (("GET", "/agents"), ("GET", "/staff/conversations"), ("GET", "/staff/access-keys"), ("POST", "/staff/access-keys")):
        assert (await client.request(method, path, headers=personal)).status_code == 403, path
    assert (await client.get("/agents", headers=company)).status_code == 200
    assert (await client.get("/staff/conversations", headers=company)).status_code == 200
