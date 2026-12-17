"""The browser extension's call: one conversation per thread, behind a personal key."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.companies.keys import issue_key
from app.db.models import Conversation, User
from app.db.repositories import save_customer
from tests.fakes import FakeGemini, call_response, text_response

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
    assert first.status_code == 200 and first.json()["reply"] == "Try this"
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


@pytest.mark.asyncio
async def test_the_chat_on_the_app_is_recorded_once_and_drives_the_reply(api):
    client, application = api
    application.state.gemini = FakeGemini([text_response(text) for text in ("Opener.", "Reply.", "Again.", "Next.", "Last.")])
    async with application.state.session_factory() as session:
        await save_customer(session, customer_id="mine", name="Mine", agents=["dating-coach"], sources=["uploads"])
        session.add(User(id="gil", customer_id="mine", name="Gil", role="admin", email="gil@mine.test", active=True, allowed_agents=[]))
        await session.commit()
        company = {"X-API-Key": await issue_key(session, "mine", "gil")}
    headers = {"X-API-Key": (await client.post("/staff/access-keys", headers=company)).json()["key"]}
    key = "okcupid.com/match/Dana/id-1"

    async def ask(**extra):
        answer = await client.post("/assist", headers=headers, json={"thread_key": key, **extra})
        assert answer.status_code == 200
        return answer.json()["thread_messages"], application.state.gemini.calls[-1]["contents"][-1].parts[0].text

    count, prompt = await ask(messages=[], text="Noa, 27. Loves yoga, wine and dogs")
    assert count == 0 and "no messages yet" in prompt
    chat = [{"mine": True, "text": "hi"}, {"mine": False, "text": "haha"}, {"mine": False, "text": "haha"}]
    count, prompt = await ask(messages=chat)
    assert count == 3 and "Me: hi\nHer: haha\nHer: haha" in prompt and "write his reply to it" in prompt

    sent = await client.post(f"/matches/{key}/sent", headers=headers, json={"text": "edited  line"})
    assert sent.json() == {"thread_messages": 4}
    # The page now shows only the newer part, with the sent message and nothing new to duplicate.
    count, prompt = await ask(messages=[chat[2], {"mine": True, "text": "edited line"}])
    assert count == 4 and "He wrote last" in prompt
    # An unread page keeps the record.
    count, prompt = await ask()
    assert count == 4 and "Me: edited line" in prompt
    assert (await client.post("/matches/okcupid.com/match/No/1/sent", headers=headers, json={"text": "x"})).status_code == 404

    # Resync makes the record match the page exactly, and creates the match if it is new.
    page = [{"mine": False, "text": "only this"}]
    for target in (key, "okcupid.com/match/New/id-2"):
        synced = await client.post(f"/matches/{target}/thread", headers=headers, json={"messages": page, "her_name": "Dana"})
        assert synced.json() == {"thread_messages": 1}
    count, prompt = await ask()
    assert count == 1 and "Her: only this" in prompt and "edited line" not in prompt.split("Conversation record")[1]
    assert (await client.post(f"/matches/{key}/thread", headers=headers, json={"messages": []})).status_code == 422

    card = {"note": "Match Dana: 29", "key": f"Match {key}", "scope": "user"}
    application.state.gemini = FakeGemini([call_response("save_note", card, "c1"), text_response("Saved."), text_response("Nothing.")])
    for expected in (True, False):
        answer = await client.post("/assist", headers=headers, json={"thread_key": key, "profile": True})
        assert answer.json()["card_saved"] is expected
    assert "Conversation record" not in application.state.gemini.calls[-1]["contents"][-1].parts[0].text


@pytest.mark.asyncio
async def test_a_silent_match_closes_and_reopens_when_she_writes(api):
    client, application = api
    application.state.gemini = FakeGemini([text_response("One."), text_response("Two.")])
    async with application.state.session_factory() as session:
        await save_customer(session, customer_id="mine", name="Mine", agents=["dating-coach"], sources=["uploads"])
        session.add(User(id="gil", customer_id="mine", name="Gil", role="admin", email="gil@mine.test", active=True, allowed_agents=[]))
        await session.commit()
        company = {"X-API-Key": await issue_key(session, "mine", "gil")}
    headers = {"X-API-Key": (await client.post("/staff/access-keys", headers=company)).json()["key"]}
    key = "okcupid.com/match/Dana/id-1"
    chat = [{"mine": False, "text": "hi"}, {"mine": True, "text": "hey"}]
    assert (await client.post("/assist", headers=headers, json={"thread_key": key, "messages": chat})).status_code == 200

    async def listed():
        row = (await client.get("/matches?platform=okcupid", headers=headers)).json()[0]
        return row["status"], row.get("close_reason")

    assert await listed() == ("active", None)
    async with application.state.session_factory() as session:
        row = (await session.execute(select(Conversation))).scalars().one()
        old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        row.match_thread = [{**message, "at": old} for message in row.match_thread]
        await session.commit()
    # Reading the same chat again does not make the silence younger.
    assert (await client.post(f"/matches/{key}/thread", headers=headers, json={"messages": chat})).status_code == 200
    assert await listed() == ("closed", "no_reply")
    assert (await client.post("/assist", headers=headers, json={"thread_key": key, "messages": chat})).status_code == 409
    again = [*chat, {"mine": False, "text": "sorry, busy week"}]
    assert (await client.post("/assist", headers=headers, json={"thread_key": key, "messages": again})).status_code == 200
    assert await listed() == ("active", None)

    # Other reasons stay closed whatever she writes.
    closed = await client.post(f"/matches/{key}/close", headers=headers, json={"reason": "unmatched"})
    assert closed.json()["close_reason"] == "unmatched"
    assert (await client.post("/assist", headers=headers, json={"thread_key": key, "messages": again})).status_code == 409
    # The user can reopen any closed match; an old silence does not close it again at once.
    async with application.state.session_factory() as session:
        row = (await session.execute(select(Conversation))).scalars().one()
        row.match_thread = [{"mine": True, "text": "hey", "at": "2020-01-01T00:00:00+00:00"}]
        await session.commit()
    assert (await client.post(f"/matches/{key}/reopen", headers=headers, json={})).json()["status"] == "active"
    assert await listed() == ("active", None)
    assert (await client.post("/matches/okcupid.com/match/No/1/reopen", headers=headers, json={})).status_code == 404
