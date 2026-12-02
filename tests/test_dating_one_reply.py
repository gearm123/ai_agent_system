"""One user turn gives the dating coach exactly one visible message."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core.runner import run_agent
from app.db.repositories import list_messages, save_customer, sync_agents
from tests.conftest import make_settings
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_gemini_input import _agents


def _text_and_call(text: str, name: str, args: dict) -> SimpleNamespace:
    response = call_response(name, args)
    response.candidates[0].content.parts.insert(0, SimpleNamespace(text=text, function_call=None))
    return response


async def _turn(session, responses):
    agents, registry = _agents()
    gemini = FakeGemini(responses)
    result = await run_agent(
        session=session,
        agent=agents["dating-coach"],
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents=agents,
        customer_id="mine",
        user_id="dana",
        message="חוף הילטון",
        task=None,
        context={},
        trigger="chat",
        conversation_id=None,
    )
    messages = await list_messages(session, result.conversation_id)
    shown = [m.content["text"] for m in messages if m.role == "model" and m.type in {"text", "notice"}]
    return result, shown, gemini


@pytest.mark.asyncio
async def test_one_turn_yields_one_assistant_message(session):
    await sync_agents(session)
    await save_customer(session, customer_id="mine", name="Mine", agents=["dating-coach"], sources=["uploads"])
    note = {"note": "Match Noa: surfs.", "key": "Match Noa"}

    # Text sent with a note save ends the turn; the model is not asked again.
    result, shown, gemini = await _turn(
        session, [_text_and_call("איזה אזור בעיר?", "save_note", note), text_response("An invented follow-up.")]
    )
    assert shown == ["איזה אזור בעיר?"] and result.reply == shown[0] and len(gemini.calls) == 1

    # Several texts in one run: only the final one is shown.
    result, shown, _gemini = await _turn(
        session, [_text_and_call("Early draft.", "search_notes", {"query": "Noa"}), text_response("Final.")]
    )
    assert shown == ["Final"] and result.reply == "Final"

    # Text with a lookup and nothing after it is still delivered.
    result, shown, _gemini = await _turn(
        session, [_text_and_call("Only text.", "search_notes", {"query": "Noa"}), text_response("")]
    )
    assert shown == ["Only text"] and result.reply == "Only text"

    # A reply the retry checks would normally question is left alone.
    offer = "I couldn't find it. If you want, I can search again."
    result, shown, gemini = await _turn(session, [text_response(offer), text_response("A retry.")])
    assert shown == [offer.rstrip(".")] and len(gemini.calls) == 1
