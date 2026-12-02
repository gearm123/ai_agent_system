"""The playbook reaches the dating coach of its own company, and nobody else."""

from __future__ import annotations

import pytest

from app.core.context_builder import PLAYBOOK_HEADING
from app.core.runner import run_agent
from app.db.models import CustomerConfig
from app.db.repositories import save_customer, sync_agents
from tests.conftest import make_settings
from tests.fakes import FakeGemini, text_response
from tests.test_gemini_input import _agents, frozen  # noqa: F401


async def _prompt(session, agent_name: str, company: str) -> str:
    agents, registry = _agents()
    gemini = FakeGemini([text_response("Ok.")])
    await run_agent(
        session=session,
        agent=agents[agent_name],
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents=agents,
        customer_id=company,
        user_id="dana",
        message="Hello",
        task=None,
        context={},
        trigger="chat",
        conversation_id=None,
    )
    return gemini.calls[0]["system_instruction"]


@pytest.mark.asyncio
async def test_playbook_is_added_for_the_dating_coach_of_that_company_only(session, frozen):
    await sync_agents(session)
    for company in ("mine", "theirs"):
        await save_customer(session, customer_id=company, name=company, agents=["dating-coach", "office-assistant"], sources=["uploads"])
    coach = await _prompt(session, "dating-coach", "mine")
    office = await _prompt(session, "office-assistant", "mine")
    assert PLAYBOOK_HEADING not in coach
    config = await session.get(CustomerConfig, "mine")
    if config is None:
        config = CustomerConfig(customer_id="mine")
        session.add(config)
    config.dating_playbook = "   "
    await session.commit()
    assert await _prompt(session, "dating-coach", "mine") == coach
    config = await session.get(CustomerConfig, "mine")
    config.dating_playbook = "Ask about travel first."
    await session.commit()
    with_playbook = await _prompt(session, "dating-coach", "mine")
    block = f"{PLAYBOOK_HEADING}:\nAsk about travel first."
    assert with_playbook.index("Language: Answer") < with_playbook.index(block) < with_playbook.index("Current date and time:")
    assert with_playbook.replace(block + "\n\n", "") == coach
    assert await _prompt(session, "office-assistant", "mine") == office
    assert "Ask about travel first." not in await _prompt(session, "dating-coach", "theirs")
