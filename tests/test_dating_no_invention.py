"""The dating coach sees only its own match's card, and never answers with nothing."""

from __future__ import annotations

import pytest

from app.api.drafts import kind_of
from app.core.context_builder import load_notes
from app.core.runner import NO_REPLY
from app.db.repositories import create_note, save_customer, sync_agents
from tests.fakes import FakeGemini, text_response
from tests.test_dating_one_reply import _turn


@pytest.mark.asyncio
async def test_only_style_notes_and_this_threads_card_are_loaded(session):
    await sync_agents(session)
    await save_customer(session, customer_id="mine", name="Mine", agents=["dating-coach"], sources=["uploads"])
    for key, content in (
        ("Style: tone", "Style: short."),
        ("Match tinder.com/chat/1", "Match Noa: surfs."),
        ("Match tinder.com/chat/2", "Match Noa: was in Japan."),
        (None, "Noa likes Japan."),
    ):
        await create_note(session, customer_id="mine", agent_name="dating-coach", user_id=None, content=content,
                          source="agent", created_by="dating-coach", key=key)

    async def loaded(thread_key):
        notes = await load_notes(session, customer_id="mine", agent_name="dating-coach", user_id="dana",
                                 message="Noa Japan", limit=20, thread_key=thread_key)
        return [note.content for note in notes]

    assert await loaded("tinder.com/chat/1") == ["Style: short.", "Match Noa: surfs."]
    assert await loaded(None) == ["Style: short."]


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", ["", "[mode: Warm — she is warm]"])
async def test_no_text_is_asked_again_once_then_tagged(session, empty):
    await sync_agents(session)
    await save_customer(session, customer_id="mine", name="Mine", agents=["dating-coach"], sources=["uploads"])

    result, shown, gemini = await _turn(session, [text_response(empty), text_response("Hey")])
    assert result.reply == "Hey" and shown == ["Hey"] and len(gemini.calls) == 2

    result, shown, gemini = await _turn(session, [text_response(empty), text_response(empty)])
    assert result.reply == NO_REPLY and shown == [NO_REPLY] and len(gemini.calls) == 2


def test_the_new_tagged_lines_are_never_drafts():
    assert kind_of("📄 Need her profile", True) is None and kind_of(NO_REPLY, True) is None
