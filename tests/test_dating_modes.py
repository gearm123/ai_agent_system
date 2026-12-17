"""The coach reads the moment, records the mode with each draft, and the core playbook stays as written."""

from __future__ import annotations

import hashlib

import pytest

from app.agents.configurations import DATING_COACH
from app.db.models import Draft
from tests.fakes import FakeGemini, text_response
from tests.test_drafts import _users

CORE_SHA256 = "57ddb3d1f10712f5d75c105bfda35383f37bc5552565d9dedbc4c0b15426ba87"
THREAD = "tinder.com/chat/9"


def test_the_core_playbook_is_unchanged_and_ranks_above_the_guidelines_and_modes():
    text = DATING_COACH["instructions"].replace("\r\n", "\n")
    start = text.index("PLAYBOOK — how the user")
    end_mark = "An owner's playbook, when one is given, takes priority over this one."
    core = text[start:text.index(end_mark) + len(end_mark)]
    assert hashlib.sha256(core.encode()).hexdigest() == CORE_SHA256
    assert text.index("CORE PLAYBOOK") < start < text.index("WORKING GUIDELINES") < text.index("MODES —")
    assert "never override it" in text and "the mode never changes who he is" in text


async def _assist(client, headers, **extra):
    return await client.post("/assist", headers=headers, json={"thread_key": THREAD, "create_draft": True, "text": "Noa, 27. Loves yoga, wine and dogs", **extra})


@pytest.mark.asyncio
async def test_the_mode_is_stored_with_the_draft_and_the_reply_has_no_mode_line(api):
    client, application = api
    application.state.gemini = FakeGemini([text_response("[mode: Warm — she is flirty]\nאהבתי, גם אני")])
    company, personal = (await _users(application))["gil"]
    answer = (await _assist(client, personal)).json()
    assert answer["reply"] == "אהבתי גם אני" and answer["mode"] == "Warm" and answer["mode_reason"] == "she is flirty"
    shown = (await client.get("/staff/drafts", headers=company)).json()
    assert [(row["draft_text"], row["mode"], row["mode_reason"]) for row in shown] == [("אהבתי גם אני", "Warm", "she is flirty")]
    async with application.state.session_factory() as session:
        assert (await session.get(Draft, answer["draft_id"])).mode == "Warm"


@pytest.mark.asyncio
async def test_two_playful_replies_in_a_row_are_not_allowed(api):
    client, application = api
    gemini = FakeGemini([
        text_response("[mode: Playful — she joked]\nחחח קטלת"),
        text_response("[mode: Playful — again]\nעוד בדיחה"),
        text_response("[mode: Genuine — answer her]\nנשמע טוב, מה את עושה בסופ\"ש?"),
    ])
    application.state.gemini = gemini
    company, personal = (await _users(application))["gil"]
    assert (await _assist(client, personal)).json()["mode"] == "Playful"
    second = (await _assist(client, personal, text="חחח")).json()
    assert second["mode"] == "Genuine" and second["reply"].startswith("נשמע טוב")
    assert len(gemini.calls) == 3 and "must not be" in str(gemini.calls[1]) and "Required mode for this reply: Genuine" in str(gemini.calls[2])


@pytest.mark.asyncio
async def test_another_draft_can_be_written_in_a_chosen_mode(api):
    client, application = api
    application.state.gemini = FakeGemini([
        text_response("[mode: Playful — joke]\nחחח"),
        text_response("[mode: Calm — dry]\nטוב, שיהיה לך ערב נעים"),
    ])
    company, personal = (await _users(application))["gil"]
    draft = (await _assist(client, personal)).json()["draft_id"]
    again = await client.post(f"/staff/drafts/{draft}/regenerate", headers=company, json={"mode": "Calm"})
    assert again.status_code == 200
    assert (again.json()["id"], again.json()["draft_text"], again.json()["mode"], again.json()["status"]) == (draft, "טוב שיהיה לך ערב נעים", "Calm", "pending")
    assert "Required mode for this reply: Calm" in str(application.state.gemini.calls[1])
    assert (await client.post(f"/staff/drafts/{draft}/regenerate", headers=company, json={"mode": "Nope"})).status_code == 422
    await client.post(f"/staff/drafts/{draft}/approve", headers=company, json={"draft_text": "x"})
    assert (await client.post(f"/staff/drafts/{draft}/regenerate", headers=company, json={"mode": "Calm"})).status_code == 409


@pytest.mark.asyncio
async def test_the_runner_gets_exactly_the_text_that_was_approved(api):
    client, application = api
    application.state.gemini = FakeGemini([
        text_response("[mode: Playful — joke]\nהטקסט הישן"),
        text_response("[mode: Calm — dry]\nהטקסט החדש"),
    ])
    company, personal = (await _users(application))["gil"]
    draft = (await _assist(client, personal)).json()["draft_id"]
    new = (await client.post(f"/staff/drafts/{draft}/regenerate", headers=company, json={"mode": "Calm"})).json()
    assert new["draft_text"] == "הטקסט החדש"
    approved = (await client.post(f"/staff/drafts/{draft}/approve", headers=company, json={"draft_text": new["draft_text"]})).json()
    digest = hashlib.sha256("הטקסט החדש".encode()).hexdigest()
    assert (approved["approved_text"], approved["approved_hash"]) == ("הטקסט החדש", digest)
    listed = (await client.get("/drafts?status=approved", headers=personal)).json()
    assert [(d["draft_text"], d["approved_text"], d["approved_hash"]) for d in listed] == [("הטקסט החדש", "הטקסט החדש", digest)]
    claimed = (await client.post(f"/drafts/{draft}/claim", headers=personal)).json()
    assert (claimed["status"], claimed["draft_text"], claimed["approved_hash"]) == ("sending", "הטקסט החדש", digest)
    assert (await client.post(f"/staff/drafts/{draft}/edit", headers=company, json={"draft_text": "אחר"})).status_code == 409


@pytest.mark.asyncio
async def test_an_edit_or_a_new_draft_after_approval_needs_approval_again(api):
    client, application = api
    application.state.gemini = FakeGemini([text_response("[mode: Genuine — x]\nאחד"), text_response("[mode: Warm — y]\nשלוש")])
    company, personal = (await _users(application))["gil"]
    draft = (await _assist(client, personal)).json()["draft_id"]
    await client.post(f"/staff/drafts/{draft}/approve", headers=company, json={"draft_text": "שניים"})
    edited = (await client.post(f"/staff/drafts/{draft}/edit", headers=company, json={"draft_text": "שניים ועוד"})).json()
    assert (edited["status"], edited["draft_text"], edited["approved_hash"]) == ("pending", "שניים ועוד", None)
    assert (await client.get("/drafts?status=approved", headers=personal)).json() == []
    assert (await client.post(f"/drafts/{draft}/claim", headers=personal)).status_code == 409

    await client.post(f"/staff/drafts/{draft}/approve", headers=company, json={"draft_text": "שניים ועוד"})
    again = (await client.post(f"/staff/drafts/{draft}/regenerate", headers=company, json={"mode": "Warm"})).json()
    assert (again["status"], again["draft_text"], again["approved_text"]) == ("pending", "שלוש", None)
    assert (await client.get("/drafts?status=approved", headers=personal)).json() == []


def test_texting_removes_commas_and_periods_but_keeps_numbers_ellipses_and_marks():
    from app.api.drafts import texting

    assert texting("חחח אהבתי, גם אני רוצה כלב. יאללה, תשאירי מספר.") == "חחח אהבתי גם אני רוצה כלב יאללה תשאירי מספר"
    assert texting("Sounds good, see you at 20:30. Bring 3.5 liters, ok?") == "Sounds good see you at 20:30 Bring 3.5 liters ok?"
    assert texting("wait...  really, no way!") == "wait... really no way!"
    assert texting("היי,מה נשמע.מעולה") == "היי מה נשמע מעולה"
    assert texting("שורה ראשונה.\nשורה שנייה, 1,000 שקל 😉") == "שורה ראשונה\nשורה שנייה 1,000 שקל 😉"
    assert texting("מה קורה?! ,") == "מה קורה?!"


@pytest.mark.asyncio
async def test_drafts_are_cleaned_but_tagged_notes_are_not(api):
    client, application = api
    application.state.gemini = FakeGemini([text_response("[mode: Warm — x]\nאהבתי, גם אני. נדבר מחר."), text_response("✋ Let it go: no interest. Dry, short.")])
    company, personal = (await _users(application))["gil"]
    first = (await _assist(client, personal)).json()
    assert first["reply"] == "אהבתי גם אני נדבר מחר"
    assert (await client.get("/staff/drafts", headers=company)).json()[0]["draft_text"] == "אהבתי גם אני נדבר מחר"
    second = (await _assist(client, personal, text="חחח")).json()
    assert second["reply"] == "✋ Let it go: no interest. Dry, short"
