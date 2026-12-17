"""Three guards on the dating coach: no opener without profile facts, no bracket tags, no unchecked facts about her."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.api.drafts import strip_tags
from app.core.claims import COULDNT, facts_from_text, has_profile_facts
from app.db.models import Draft, RunEvent
from tests.fakes import FakeGemini, text_response
from tests.test_drafts import _users

FULL_PROFILE = "Liza, 27\nMy bio\nHeight - 162 cm\nMy interests\nYoga\nWine\nDogs"


async def _assist(api, replies, claims=(), **extra):
    client, application = api
    gemini = FakeGemini([text_response(reply) for reply in replies])
    gemini.claim_results = [list(c) for c in claims]
    application.state.gemini = gemini
    _company, personal = (await _users(application))["gil"]
    body = {"thread_key": "bumble.com/chat/Liza-27", "create_draft": True, "platform": "bumble",
            "bumble_state": "CAN_OPEN", "her_name": "Liza", **extra}
    answer = await client.post("/assist", headers=personal, json=body)
    return answer, gemini, application


# 1. No facts, no opener.

@pytest.mark.parametrize("text, name, expected", [
    ("Liza, 27\nMy bio\n", "Liza", False),
    ("Match Liza, 27. Bio: empty. Stage: new match, no messages yet.", "Liza", False),
    ("Match Daniel: 35, on Bumble, stage: new match, no messages yet.", "Daniel", False),
    ("Match Bar: Bar Lahav, age 26, bio is empty. Stage: new match, no conversation yet.", "Bar", False),
    ("היי", "", False),
    ("", "Liza", False),
    (FULL_PROFILE, "Liza", True),
    ("Match Liza, 27. Bio: empty except for lawyer emoji. Height 162, active, interests: yoga, wine, dogs.", "Liza", True),
    ("Match Sivan: 33, CEO Education Company at Community Centers Company, stage: new profile sync", "Sivan", True),
])
def test_what_counts_as_a_profile(text, name, expected):
    assert has_profile_facts(text, name) is expected


@pytest.mark.asyncio
async def test_an_opener_with_only_a_name_and_age_is_not_written(api):
    answer, gemini, _ = await _assist(api, ["[mode: Genuine — x]\nהיי"], text="Liza, 27\nMy bio\n")
    body = answer.json()
    assert answer.status_code == 200 and body["reply"] == "📄 Need her profile" and "draft_id" not in body
    assert gemini.calls == [] and gemini.claim_calls == []


@pytest.mark.asyncio
async def test_an_opener_from_a_real_profile_is_written(api):
    answer, gemini, _ = await _assist(api, ["[mode: Genuine — x]\nאיזה כלב יש לך"], text=FULL_PROFILE)
    assert answer.json()["reply"] == "איזה כלב יש לך" and answer.json()["draft_id"] and len(gemini.calls) == 1


# 2. Bracket tags never reach a draft.

@pytest.mark.parametrize("raw, clean", [
    ("[genuine] היי\n[playful] מה קורה", "היי\nמה קורה"),
    ("[mode: Warm — x]\n[Playful] hey", "[mode: Warm — x]\nhey"),
    ("hey [not a tag] there", "hey [not a tag] there"),
])
def test_strip_tags(raw, clean):
    assert strip_tags(raw) == clean


@pytest.mark.asyncio
async def test_a_tagged_reply_is_saved_without_the_tag(api):
    answer, _, _ = await _assist(api, ["[mode: Genuine — x]\n[genuine] ראיתי שיש לך כלב"], text=FULL_PROFILE)
    assert answer.json()["reply"] == "ראיתי שיש לך כלב"


# 3. The fact check.

@pytest.mark.asyncio
async def test_a_clean_message_passes_the_check_and_it_is_logged(api):
    answer, gemini, application = await _assist(api, ["[mode: Genuine — x]\nאיזה כלב יש לך"], text=FULL_PROFILE)
    assert answer.json()["draft_id"] and len(gemini.claim_calls) == 1
    assert "Her profile text:" in gemini.claim_calls[0]["sources"] and "Dogs" in gemini.claim_calls[0]["sources"]
    async with application.state.session_factory() as session:
        events = (await session.execute(select(RunEvent).where(RunEvent.kind == "fact_check"))).scalars().all()
    assert [e.detail["outcome"] for e in events] == ["clean"]


@pytest.mark.asyncio
async def test_an_invented_fact_is_written_again_with_it_forbidden(api):
    answer, gemini, application = await _assist(
        api, ["[mode: Genuine — x]\nראיתי שאת מחיפה", "[mode: Genuine — x]\nאיזה כלב יש לך"],
        claims=[["she lives in Haifa"], []], text=FULL_PROFILE)
    body = answer.json()
    assert body["reply"] == "איזה כלב יש לך" and body["draft_id"]
    assert len(gemini.calls) == 2 and "Forbidden, never mention it: she lives in Haifa" in gemini.calls[1]["contents"][-1].parts[0].text
    async with application.state.session_factory() as session:
        events = (await session.execute(select(RunEvent).where(RunEvent.kind == "fact_check").order_by(RunEvent.seq))).scalars().all()
    assert [(e.detail["outcome"], e.detail["unsupported"]) for e in events] == [("unsupported", ["she lives in Haifa"]), ("clean", [])]


@pytest.mark.asyncio
async def test_a_message_that_still_invents_a_fact_is_not_a_draft(api):
    answer, gemini, application = await _assist(
        api, ["[mode: Genuine — x]\nראיתי שאת מחיפה", "[mode: Genuine — x]\nאת עדיין בחיפה"],
        claims=[["Haifa"], ["Haifa"]], text=FULL_PROFILE)
    body = answer.json()
    assert answer.status_code == 200 and body["reply"] == COULDNT and "draft_id" not in body and "mode" not in body
    assert len(gemini.calls) == 2
    async with application.state.session_factory() as session:
        assert (await session.execute(select(Draft))).scalars().all() == []


@pytest.mark.asyncio
async def test_a_broken_checker_does_not_block_the_message(api):
    client, application = api
    gemini = FakeGemini([text_response("[mode: Genuine — x]\nאיזה כלב יש לך")])

    async def broken(draft, sources):
        raise RuntimeError("down")

    gemini.check_claims = broken
    application.state.gemini = gemini
    _company, personal = (await _users(application))["gil"]
    answer = await client.post("/assist", headers=personal, json={
        "thread_key": "bumble.com/chat/Liza-27", "create_draft": True, "text": FULL_PROFILE, "platform": "bumble", "bumble_state": "CAN_OPEN"})
    assert answer.json()["draft_id"]


def test_the_checkers_answer_is_read_strictly():
    assert facts_from_text('{"unsupported": ["Haifa", " "]}') == ["Haifa"]
    assert facts_from_text('```json\n["a job"]\n```') == ["a job"]
    assert facts_from_text("not json") == [] and facts_from_text("") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("said", ["what", "?", "חחח"])
async def test_her_short_pasted_message_is_a_reply_not_an_opener(api, said):
    answer, gemini, _ = await _assist(api, ["[mode: Genuine — x]\nמה לא ברור"], text=said, bumble_state="", platform="tinder")
    assert answer.json()["reply"] == "מה לא ברור" and len(gemini.calls) == 1
