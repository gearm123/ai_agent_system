"""A coach message in a match's chat becomes the draft, and the mode line is not shown."""

from __future__ import annotations

import pytest

from tests.fakes import FakeGemini, call_response, text_response
from tests.test_drafts import _users


@pytest.mark.asyncio
async def test_use_as_draft_by_button_and_by_asking(api):
    client, application = api
    application.state.gemini = FakeGemini([
        text_response("[mode: Warm — x]\nfirst"),
        text_response("[mode: Calm — x]\nsecond"),
        call_response("save_draft", {"text": "third"}),
        text_response("third"),
    ])
    company, personal = (await _users(application))["gil"]
    asked = await client.post("/assist", headers=personal, json={"thread_key": "tinder.com/chat/1", "create_draft": True, "text": "Noa, 27. Loves yoga, wine and dogs"})
    conversation, draft = asked.json()["conversation_id"], asked.json()["draft_id"]
    say = {"agent_name": "dating-coach", "message": "shorter"}
    path = f"/staff/conversations/{conversation}/messages"
    assert (await client.post(path, headers=company, json=say)).json()["reply"] == "second"

    thread = (await client.get(path, headers=company)).json()
    shown = [m for m in thread["messages"] if m["role"] == "model" and m["type"] == "text"]
    assert thread["match"] and [m["content"]["text"] for m in shown] == ["first", "second"]

    use = {"conversation_id": conversation, "message_id": shown[1]["id"]}
    used = (await client.post("/staff/drafts/use", headers=company, json=use)).json()
    assert (used["id"], used["draft_text"], used["status"]) == (draft, "second", "pending")

    # An approved draft is left alone: asking in words adds a new pending one.
    await client.post(f"/staff/drafts/{draft}/approve", headers=company, json={"draft_text": "second"})
    await client.post(path, headers=company, json={**say, "message": "make this the draft: third"})
    rows = (await client.get("/staff/drafts", headers=company)).json()
    assert sorted((row["draft_text"], row["status"]) for row in rows) == [("second", "approved"), ("third", "pending")]


@pytest.mark.asyncio
async def test_a_failed_run_is_an_error_not_a_draft(api):
    client, application = api
    application.state.gemini = FakeGemini([])
    company, personal = (await _users(application))["gil"]
    answer = await client.post("/assist", headers=personal, json={"thread_key": "tinder.com/chat/1", "create_draft": True, "text": "Noa, 27. Loves yoga, wine and dogs"})
    assert answer.status_code == 502
    assert (await client.get("/staff/drafts", headers=company)).json() == []
