"""The dating coach's model is a setting, and it thinks only a little."""

from __future__ import annotations

import pytest

from app.core.runner import run_agent
from app.db.repositories import save_customer, sync_agents
from tests.conftest import make_settings
from tests.fakes import FakeGemini, text_response
from tests.test_gemini_input import _agents


@pytest.mark.asyncio
async def test_only_the_dating_coach_takes_the_model_setting_and_low_thinking(session):
    await sync_agents(session)
    await save_customer(session, customer_id="mine", name="Mine", agents=["dating-coach", "office-assistant"], sources=["uploads"])
    agents, registry = _agents()
    gemini = FakeGemini([text_response("Ok."), text_response("Ok.")])
    for name in ("dating-coach", "office-assistant"):
        await run_agent(
            session=session,
            agent=agents[name],
            settings=make_settings(dating_coach_model="gemini-test-model"),
            registry=registry,
            gemini=gemini,
            agents=agents,
            customer_id="mine",
            user_id="dana",
            message="Hello",
            task=None,
            context={},
            trigger="chat",
            conversation_id=None,
        )
    coach, office = gemini.calls
    assert coach["model"] == "gemini-test-model" and coach["thinking_level"] == "low"
    assert office["model"] == agents["office-assistant"].model and "thinking_level" not in office
    assert make_settings().dating_coach_model == agents["dating-coach"].model
