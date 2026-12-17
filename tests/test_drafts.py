"""The drafts queue: an automation fills it with a personal key, only its user decides."""

from __future__ import annotations

import pytest

from app.companies.keys import issue_key
from app.db.models import Conversation, User
from app.db.repositories import save_customer
from tests.fakes import FakeGemini, text_response


async def _users(application, agents=("dating-coach",)):
    keys = {}
    async with application.state.session_factory() as session:
        await save_customer(session, customer_id="mine", name="Mine", agents=list(agents), sources=["uploads"])
        for name in ("gil", "other"):
            session.add(User(id=name, customer_id="mine", name=name, role="admin", email=f"{name}@mine.test", active=True, allowed_agents=[]))
        await session.commit()
        for name in ("gil", "other"):
            company = {"X-API-Key": await issue_key(session, "mine", name)}
            personal = {"X-API-Key": await issue_key(session, "mine", name, personal=True)}
            keys[name] = (company, personal)
    return keys


@pytest.mark.asyncio
async def test_a_draft_is_created_approved_and_sent_only_by_its_user(api):
    client, application = api
    application.state.gemini = FakeGemini([text_response("מה שלומך?"), text_response("✋ Let it go: no interest")])
    keys = await _users(application)
    company, personal = keys["gil"]
    other_company, other = keys["other"]
    thread = "tinder.com/chat/1"

    first = await client.post("/assist", headers=personal, json={"thread_key": thread, "create_draft": True, "her_name": "Noa", "text": "Noa, 27. Loves yoga, wine and dogs"})
    second = await client.post("/assist", headers=personal, json={"thread_key": thread, "create_draft": True, "text": "Noa, 27. Loves yoga, wine and dogs"})
    reply_id, info_id = first.json()["draft_id"], second.json()["draft_id"]

    async with application.state.session_factory() as session:
        assert (await session.get(Conversation, first.json()["conversation_id"])).title == "Noa · Tinder"

    pending = (await client.get("/staff/drafts", headers=company)).json()
    assert [(row["id"], row["kind"]) for row in pending] == [(reply_id, "opener"), (info_id, "let_go")]
    assert pending[0]["her_name"] == "Noa" and pending[0]["platform"] == "tinder.com" and pending[0]["her_last_messages"] == "Noa, 27. Loves yoga, wine and dogs"

    # Another user sees and touches nothing, and a personal key cannot approve.
    assert (await client.get("/staff/drafts", headers=other_company)).json() == []
    assert (await client.get("/drafts?status=pending", headers=other)).json() == []
    assert (await client.post(f"/staff/drafts/{reply_id}/approve", headers=other_company, json={"draft_text": "x"})).status_code == 404
    assert (await client.post(f"/drafts/{reply_id}/stale", headers=other)).status_code == 404
    assert (await client.post("/drafts", headers=other, json={"thread_key": thread, "draft_text": "x"})).status_code == 404
    stolen = {"thread_key": thread, "draft_text": "x", "conversation_id": first.json()["conversation_id"]}
    assert (await client.post("/drafts", headers=other, json=stolen)).status_code == 404
    assert (await client.get("/staff/drafts", headers=personal)).status_code == 403
    assert (await client.post(f"/staff/drafts/{reply_id}/approve", headers=personal, json={"draft_text": "x"})).status_code == 403

    assert (await client.post(f"/drafts/{reply_id}/sent", headers=personal)).status_code == 409
    assert (await client.post(f"/staff/drafts/{info_id}/approve", headers=company, json={"draft_text": "x"})).status_code == 400
    assert (await client.post(f"/staff/drafts/{reply_id}/approve", headers=company, json={"draft_text": "ערוך"})).status_code == 200

    approved = (await client.get("/drafts?status=approved", headers=personal)).json()
    assert [(row["id"], row["draft_text"]) for row in approved] == [(reply_id, "ערוך")]
    assert (await client.post(f"/drafts/{reply_id}/sent", headers=personal)).json()["status"] == "sent"
    assert (await client.post(f"/drafts/{reply_id}/stale", headers=personal)).status_code == 409

    made = await client.post("/drafts", headers=personal, json={"thread_key": thread, "draft_text": "עוד"})
    assert made.status_code == 200 and made.json()["status"] == "pending" and made.json()["conversation_id"] == first.json()["conversation_id"]
    assert (await client.post(f"/drafts/{made.json()['id']}/stale", headers=personal)).json()["status"] == "stale"

    # Dismissing the let_go draft closes the match, so nothing else in it can be approved.
    left = (await client.post("/drafts", headers=personal, json={"thread_key": thread, "draft_text": "x"})).json()["id"]
    assert (await client.post(f"/staff/drafts/{info_id}/skip", headers=company)).json()["status"] == "skipped"
    assert (await client.post(f"/staff/drafts/{left}/approve", headers=company, json={"draft_text": "x"})).status_code == 409


@pytest.mark.asyncio
async def test_drafts_need_the_dating_coach(api):
    client, application = api
    keys = await _users(application, agents=("office-assistant",))
    company, personal = keys["gil"]
    assert (await client.get("/drafts", headers=personal)).status_code == 403
    assert (await client.get("/staff/drafts", headers=company)).status_code == 403


@pytest.mark.asyncio
async def test_a_draft_that_was_not_sent_shows_why_and_can_be_retried(api):
    client, application = api
    application.state.gemini = FakeGemini([text_response("היי")])
    company, personal = (await _users(application))["gil"]
    thread = "tinder.com/chat/1"
    draft = (await client.post("/assist", headers=personal, json={"thread_key": thread, "create_draft": True, "text": "Noa, 27. Loves yoga, wine and dogs"})).json()["draft_id"]
    failed = f"/drafts/{draft}/not_sent"

    assert (await client.post(failed, headers=personal, json={"reason": "x"})).status_code == 409
    await client.post(f"/staff/drafts/{draft}/approve", headers=company, json={"draft_text": "היי"})
    assert (await client.post(failed, headers=personal, json={"reason": "lost focus"})).json()["status"] == "not_sent"
    shown = (await client.get("/staff/drafts", headers=company)).json()
    assert [(row["status"], row["failure_reason"]) for row in shown] == [("not_sent", "lost focus")]
    assert (await client.get("/drafts?status=approved", headers=personal)).json() == []
    assert (await client.post(f"/staff/drafts/{draft}/retry", headers=personal)).status_code == 403

    again = (await client.post(f"/staff/drafts/{draft}/retry", headers=company)).json()
    assert (again["status"], again["failure_reason"]) == ("approved", "")

    # Ending the match takes a draft that was not sent out of the queue.
    await client.post(failed, headers=personal, json={"reason": "again"})
    assert (await client.post(f"/staff/drafts/{draft}/end", headers=company)).status_code == 200
    assert (await client.get("/staff/drafts", headers=company)).json() == []


@pytest.mark.asyncio
async def test_a_your_move_card_closes_the_match_and_stays_until_dismissed(api):
    client, application = api
    application.state.gemini = FakeGemini([text_response("היי"), text_response("🔔 Your move: she shared a number")])
    company, personal = (await _users(application))["gil"]
    thread = "tinder.com/chat/1"
    ask = {"thread_key": thread, "create_draft": True, "text": "Noa, 27. Loves yoga, wine and dogs"}
    earlier = (await client.post("/assist", headers=personal, json=ask)).json()["draft_id"]
    card = (await client.post("/assist", headers=personal, json=ask)).json()["draft_id"]

    match = (await client.get("/matches", headers=personal)).json()[0]
    assert (match["status"], match["close_reason"]) == ("closed", "escalated")
    assert [row["id"] for row in (await client.get("/staff/drafts", headers=company)).json()] == [card]
    assert (await client.post(f"/staff/drafts/{earlier}/approve", headers=company, json={"draft_text": "x"})).status_code == 409
    assert (await client.post("/assist", headers=personal, json=ask)).status_code == 409
    assert (await client.post("/drafts", headers=personal, json={"thread_key": thread, "draft_text": "x"})).status_code == 409

    assert (await client.post(f"/staff/drafts/{card}/skip", headers=company)).json()["status"] == "skipped"
    assert (await client.get("/staff/drafts", headers=company)).json() == []


@pytest.mark.asyncio
async def test_a_skipped_chat_becomes_a_match_only_when_adopted(api):
    client, application = api
    keys = await _users(application)
    company, personal = keys["gil"]
    other_company, _ = keys["other"]
    thread = "tinder.com/app/messages/ab12"
    seen = {"chats": [{"thread_key": thread, "her_name": "Chen", "reason": "you have already written there"}]}

    for _ in range(2):
        assert (await client.post("/skipped", headers=personal, json=seen)).status_code == 200
    listed = (await client.get("/staff/skipped", headers=company)).json()
    assert [(row["her_name"], row["status"]) for row in listed] == [("Chen", "skipped")]
    assert (await client.get("/matches", headers=personal)).json() == []
    assert (await client.get("/skipped", headers=personal)).json() == []
    adopt = f"/staff/skipped/{listed[0]['id']}/adopt"
    assert (await client.post(adopt, headers=other_company)).status_code == 404
    assert (await client.post(adopt, headers=personal)).status_code == 403

    assert (await client.post(adopt, headers=company)).json()["status"] == "adopt"
    assert [(row["thread_key"], row["status"]) for row in (await client.get("/matches", headers=personal)).json()] == [(thread, "active")]
    assert [row["id"] for row in (await client.get("/skipped", headers=personal)).json()] == [listed[0]["id"]]
    assert (await client.post(f"/skipped/{listed[0]['id']}/adopted", headers=personal)).status_code == 200
    assert (await client.get("/staff/skipped", headers=company)).json() == []


@pytest.mark.asyncio
async def test_a_draft_is_claimed_once_and_an_uncertain_send_waits_for_its_user(api):
    client, application = api
    application.state.gemini = FakeGemini([text_response("מה שלומך?")])
    company, personal = (await _users(application))["gil"]
    made = await client.post("/assist", headers=personal, json={"thread_key": "tinder.com/chat/1", "create_draft": True, "text": "Noa, 27. Loves yoga, wine and dogs"})
    draft = made.json()["draft_id"]
    assert (await client.post(f"/drafts/{draft}/claim", headers=personal)).status_code == 409
    await client.post(f"/staff/drafts/{draft}/approve", headers=company, json={"draft_text": "x"})

    assert (await client.post(f"/drafts/{draft}/claim", headers=personal)).json()["status"] == "sending"
    assert (await client.post(f"/drafts/{draft}/claim", headers=personal)).status_code == 409
    assert (await client.get("/drafts?status=approved", headers=personal)).json() == []

    assert (await client.post(f"/drafts/{draft}/check", headers=personal, json={"reason": "unconfirmed"})).json()["status"] == "check"
    assert (await client.post(f"/drafts/{draft}/claim", headers=personal)).status_code == 409
    shown = (await client.get("/staff/drafts", headers=company)).json()
    assert [(row["status"], row["failure_reason"]) for row in shown] == [("check", "unconfirmed")]

    assert (await client.post(f"/staff/drafts/{draft}/retry", headers=company)).json()["status"] == "approved"
    await client.post(f"/drafts/{draft}/claim", headers=personal)
    assert (await client.post(f"/drafts/{draft}/sent", headers=personal)).json()["status"] == "sent"
