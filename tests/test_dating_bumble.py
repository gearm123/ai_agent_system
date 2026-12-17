"""Bumble states from the Android app add context for the coach. Tinder and OkCupid are untouched."""

from __future__ import annotations

import pytest

from tests.fakes import FakeGemini, text_response
from tests.test_drafts import _users


async def _ask(api, **extra):
    """One /assist call in a new chat: the answer and the text the model got (None when it was not called)."""
    client, application = api
    gemini = FakeGemini([text_response("[mode: Genuine — x]\nהיי")])
    application.state.gemini = gemini
    _company, personal = (await _users(application))["gil"]
    body = {"thread_key": "bumble.com/chat/1", "create_draft": True, "text": "Noa, 27. Loves yoga, wine and dogs", **extra}
    answer = await client.post("/assist", headers=personal, json=body)
    assert answer.status_code == 200
    sent = gemini.calls[0]["contents"][-1].parts[0].text if gemini.calls else None
    return answer.json(), sent


@pytest.mark.asyncio
@pytest.mark.parametrize("state, expected", [
    ("CAN_OPEN", "single message she must reply to"),
    ("OPENING_MOVE", "Her opening question: What is your ideal Sunday?"),
    ("HER_FIRST", "She made the first move"),
])
async def test_a_bumble_state_adds_its_context(api, state, expected):
    answer, sent = await _ask(api, platform="bumble", bumble_state=state, opening_move_question="What is your ideal Sunday?")
    assert f"Bumble state: {state}" in sent and expected in sent and "core playbook still wins" in sent
    assert ("Her opening question" in sent) == (state == "OPENING_MOVE")
    assert answer["draft_id"]


@pytest.mark.asyncio
async def test_an_expired_match_makes_no_draft(api):
    answer, sent = await _ask(api, platform="bumble", bumble_state="EXPIRED")
    assert sent is None and answer["reply"] == "" and "draft_id" not in answer
    assert answer["status"] == "No draft: this match has expired."


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["CHAT", "MY_OPENER_SENT", "WAITING_FOR_HER"])
async def test_her_latest_message_gets_a_draft(api, state):
    messages = [{"mine": True, "text": "Hi"}, {"mine": False, "text": "what"}]
    answer, sent = await _ask(api, platform="bumble", bumble_state=state, messages=messages)
    assert "Her: what" in sent and answer["draft_id"] and "status" not in answer


@pytest.mark.asyncio
@pytest.mark.parametrize("state, reason", [
    ("CHAT", "waiting for her reply to your message"),
    ("MY_OPENER_SENT", "waiting for her reply to your message"),
    ("WAITING_FOR_HER", "it is her move, she has to write first"),
])
async def test_nothing_to_write_says_why(api, state, reason):
    messages = [] if state == "WAITING_FOR_HER" else [{"mine": True, "text": "Hi"}]
    answer, sent = await _ask(api, platform="bumble", bumble_state=state, messages=messages)
    assert sent is None and answer["reply"] == "" and answer["status"] == f"No draft: {reason}."


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [
    {},
    {"platform": "tinder", "bumble_state": "EXPIRED"},
    {"platform": "okcupid", "bumble_state": "CAN_OPEN", "opening_move_question": "x"},
])
async def test_without_bumble_the_prompt_is_exactly_as_before(api, extra):
    answer, sent = await _ask(api, thread_key="tinder.com/chat/1", **extra)
    assert sent == "Platform: tinder.com\nSuggest a reply\n\nNoa, 27. Loves yoga, wine and dogs\n\nThread: tinder.com/chat/1"
    assert answer["draft_id"] and "status" not in answer
