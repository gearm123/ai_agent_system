"""A match's lifecycle: listed, closed by hand or by dismissing a draft, never drafted again."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db.models import Conversation, Draft, MemoryNote, Message
from app.db.repositories import create_note
from tests.fakes import FakeGemini, text_response
from tests.test_drafts import _users


async def _card(application, thread, user_id=None):
    async with application.state.session_factory() as session:
        await create_note(session, customer_id="mine", agent_name="dating-coach", user_id=user_id,
                          content="Match Noa: hikes", source="agent", created_by="dating-coach", key=f"Match {thread}")


async def _keys(application):
    async with application.state.session_factory() as session:
        return sorted((await session.execute(select(MemoryNote.key))).scalars())


async def _open(client, headers, thread, name="Noa"):
    return await client.post("/assist", headers=headers, json={"thread_key": thread, "create_draft": True, "her_name": name, "text": f"{name}, 27. Loves yoga, wine and dogs"})


@pytest.mark.asyncio
async def test_matches_are_listed_and_closed_only_by_their_user(api):
    client, application = api
    application.state.gemini = FakeGemini([text_response("Hi"), text_response("Hey")])
    keys = await _users(application)
    company, personal = keys["gil"]
    _, other = keys["other"]
    thread, second = "https://tinder.com/chat/1", "bumble.com/chat/2"
    first = await _open(client, personal, thread)
    await _open(client, personal, second)
    assert application.state.gemini.calls[0]["contents"][-1].parts[0].text.endswith(f"Thread: {thread}")
    await _card(application, thread)
    await _card(application, second, "gil")

    listed = await client.get("/matches?platform=tinder", headers=personal)
    assert listed.json() == [{"thread_key": thread, "her_name": "Noa", "status": "active"}]
    assert (await client.get("/matches?platform=tinder", headers=other)).json() == []
    url = f"/matches/{thread}/close"
    assert (await client.post(url, headers=other, json={"reason": "let_go"})).status_code == 404
    assert (await client.post(url, headers=personal, json={"reason": "bored"})).status_code == 422

    encoded = "/matches/https%3A%2F%2Ftinder.com%2Fchat%2F1/close"
    assert (await client.post(encoded, headers=personal, json={"reason": "ended_by_user"})).status_code == 200
    again = await client.post(url, headers=personal, json={"reason": "let_go"})
    assert again.json()["close_reason"] == "ended_by_user"
    assert (await client.get("/matches?platform=tinder", headers=personal)).json()[0]["status"] == "closed"
    assert await _keys(application) == [f"Match {second}"]
    assert (await _open(client, personal, thread)).status_code == 409
    late = {"thread_key": thread, "draft_text": "x"}
    assert (await client.post("/drafts", headers=personal, json=late)).status_code == 409
    by_id = {**late, "conversation_id": first.json()["conversation_id"]}
    assert (await client.post("/drafts", headers=personal, json={**by_id, "thread_key": second})).status_code == 409
    async with application.state.session_factory() as session:
        row = await session.get(Conversation, first.json()["conversation_id"])
        assert row.thread_key == thread and row.closed_at is not None
        assert (await session.get(Draft, first.json()["draft_id"])).status == "stale"
    history = await client.get("/staff/conversations", headers=company)
    assert first.json()["conversation_id"] in [item["id"] for item in history.json()]


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,action,reason", [
    ("✋ Let it go: no interest", "skip", "let_go"),
    ("Hi", "end", "ended_by_user"),
    ("Hi", "skip", None),
    ("⏸ Her move: she writes first", "skip", None),
])
async def test_deciding_a_draft_closes_the_match(api, reply, action, reason):
    client, application = api
    application.state.gemini = FakeGemini([text_response(reply), text_response("Again")])
    company, personal = (await _users(application))["gil"]
    thread = "tinder.com/chat/1"
    first = (await _open(client, personal, thread)).json()
    extra = (await client.post("/drafts", headers=personal, json={"thread_key": thread, "draft_text": "more"})).json()
    await _card(application, thread)

    done = await client.post(f"/staff/drafts/{first['draft_id']}/{action}", headers=company)
    assert done.status_code == 200
    async with application.state.session_factory() as session:
        row = await session.get(Conversation, first["conversation_id"])
        assert (row.match_status, row.close_reason) == ("closed" if reason else "active", reason)
        assert (await session.get(Draft, extra["id"])).status == ("stale" if reason else "pending")
    assert await _keys(application) == ([] if reason else [f"Match {thread}"])
    assert (await _open(client, personal, thread)).status_code == (409 if reason else 200)


@pytest.mark.asyncio
async def test_a_match_closed_before_anything_was_saved_stays_closed(api):
    client, application = api
    _, personal = (await _users(application))["gil"]
    url = "/matches/okcupid.com/match/Gal/id-1/close"
    assert (await client.post(url, headers=personal, json={"reason": "ended_by_user"})).status_code == 404
    closed = await client.post(url, headers=personal, json={"reason": "ended_by_user", "her_name": "Gal"})
    assert closed.json()["status"] == "closed"
    rows = (await client.get("/matches?platform=okcupid", headers=personal)).json()
    assert [(row["thread_key"], row["status"]) for row in rows] == [("okcupid.com/match/Gal/id-1", "closed")]
    reopened = await client.post(url.replace("/close", "/reopen"), headers=personal, json={})
    assert reopened.json()["status"] == "active"



@pytest.mark.asyncio
async def test_an_imported_chat_keeps_its_order_once_and_never_stores_contacts(api):
    client, application = api
    application.state.gemini = FakeGemini([text_response("בכיף")])
    _, personal = (await _users(application))["gil"]
    thread = "tinder.com/app/messages/ab12"
    chat = [
        {"mine": True, "text": "היי"},
        {"mine": False, "text": "054-492-7712 או dana_c"},
        {"mine": False, "text": "www.example.com ו a@b.com"},
    ]
    for _ in range(2):
        done = await client.post(f"/matches/{thread}/thread", headers=personal, json={"messages": chat, "her_name": "Chen"})
        assert done.json() == {"thread_messages": 3}
    said = "\n".join(m["text"] for m in chat[1:])
    draft = (await client.post("/assist", headers=personal, json={
        "thread_key": thread, "create_draft": True, "text": f"Her: {said}", "her_last_messages": said,
    })).json()

    async with application.state.session_factory() as session:
        record = (await session.get(Conversation, draft["conversation_id"])).match_thread
        row = await session.get(Draft, draft["draft_id"])
        history = (await session.execute(select(Message.content).where(Message.conversation_id == draft["conversation_id"]))).scalars().all()
    assert [m["mine"] for m in record] == [True, False, False]
    kept = f"{record} {row.her_last_messages} {history}"
    for secret in ("492", "dana_c", "example.com", "a@b.com"):
        assert secret not in kept
    assert "[contact removed]" in row.her_last_messages
