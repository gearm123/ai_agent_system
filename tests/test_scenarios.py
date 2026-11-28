"""Deterministic scenarios. Each file scripts Gemini and checks the tools and the facts."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from app.agents.loader import load_agents
from app.core.registry import Registry
from app.core.runner import run_agent
from app.tools import register_all
from tests.conftest import make_settings
from tests.fakes import FakeGemini, call_response, text_response
from tests.fixtures.library import drive_files
from tests.support.drive import MemoryDrive, install
from tests.support.factory import seed_companies

SCENARIOS = sorted(Path(__file__).resolve().parent.joinpath("scenarios").glob("*.yaml"))


def _script(steps: list[dict]):
    responses = []
    for step in steps:
        if "text" in step:
            responses.append(text_response(step["text"]))
        else:
            responses.append(call_response(step["call"], step.get("args") or {}, step.get("id") or step["call"]))
    return responses


@pytest.mark.asyncio
@pytest.mark.parametrize("path", SCENARIOS, ids=[path.stem for path in SCENARIOS])
async def test_scenario(path: Path, session, monkeypatch):
    MemoryDrive.reset(drive_files())
    install(monkeypatch)
    await seed_companies(session)
    registry = Registry()
    register_all(registry)
    agents = load_agents(registry)
    for scenario in yaml.safe_load(path.read_text(encoding="utf-8")):
        gemini = FakeGemini(_script(scenario.get("fake_gemini") or []))
        result = await run_agent(
            session=session,
            agent=agents[scenario["agent"]],
            settings=make_settings(),
            registry=registry,
            gemini=gemini,
            agents=agents,
            customer_id=scenario["company"],
            user_id=scenario["user"],
            message=scenario["message"],
            task=None,
            context={"customer_id": "C-100"} if scenario["agent"] == "customer-support" else {},
            trigger="chat",
            conversation_id=None,
        )
        expect = scenario["expect"]
        called = [step.name for step in result.steps]
        cursor = 0
        for name in expect.get("tools_called") or []:
            assert name in called[cursor:], called
            cursor = called.index(name, cursor) + 1
        for name in expect.get("tools_not_called") or []:
            assert name not in called
        if "gemini_calls" in expect:
            assert len(gemini.calls) == expect["gemini_calls"]
        if expect.get("status"):
            assert result.status == expect["status"]
        for fact in expect.get("answer_contains_facts") or []:
            assert fact in (result.reply or "")
