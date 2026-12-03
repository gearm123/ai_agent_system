"""A website visitor (no signed-in user) never gets staff-only tools such as Gmail send."""

from __future__ import annotations

import pytest

from app.core.registry import Registry, ToolSpec
from app.core.runner import run_agent
from tests.conftest import make_settings
from tests.fakes import FakeGemini, text_response
from tests.test_runner import agent_with

pytestmark = pytest.mark.parents("plant")


async def _offered(session, user_id: str | None) -> set[str]:
    registry = Registry()

    async def noop(args, ctx):
        return {"ok": True}

    for name in ("email_send", "get_current_datetime"):
        registry.register(
            ToolSpec(name=name, description=name, parameters={"type": "object", "properties": {}}, implementation=noop)
        )
    gemini = FakeGemini([text_response("Hello.")])
    await run_agent(
        session=session,
        agent=agent_with("email_send", "get_current_datetime"),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id=user_id,
        message="Hi",
        task=None,
        context=None,
        trigger="chat",
    )
    return {spec.name for spec in gemini.calls[0]["declarations"]}


@pytest.mark.asyncio
async def test_visitor_run_cannot_call_gmail_send(session):
    offered = await _offered(session, None)
    assert "email_send" not in offered
    assert "get_current_datetime" in offered
