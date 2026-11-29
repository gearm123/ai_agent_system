"""Runner procedure: retries, several tools in one step, and conversation ownership."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.registry import Registry, ToolSpec
from app.core.runner import run_agent
from app.db.models import AgentRun, Message
from app.db.repositories import create_conversation
from app.llm.gemini_client import GeminiClient
from tests.conftest import make_settings
from tests.fakes import FakeGemini, RateLimit, ServerError, text_response
from tests.support.factory import seed_companies
from tests.test_runner import agent_with, registry_with_clock


def two_calls() -> SimpleNamespace:
    first = SimpleNamespace(name="get_current_datetime", args={}, id="a")
    second = SimpleNamespace(name="get_current_datetime", args={}, id="b")
    parts = [
        SimpleNamespace(text=None, function_call=first),
        SimpleNamespace(text=None, function_call=second),
    ]
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=parts))],
        usage_metadata=SimpleNamespace(prompt_token_count=8, candidates_token_count=2),
        text=None,
    )


@pytest.mark.asyncio
async def test_every_call_in_one_step_runs_and_the_run_stores_tokens(session):
    gemini = FakeGemini([two_calls(), text_response("Both times are in.")])
    result = await run_agent(
        session=session,
        agent=agent_with("get_current_datetime"),
        settings=make_settings(),
        registry=registry_with_clock(),
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="What time is it, twice?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert result.status == "completed"
    assert [step.name for step in result.steps] == ["get_current_datetime", "get_current_datetime"]
    rows = list((await session.execute(select(Message).order_by(Message.seq))).scalars())
    kinds = [row.type for row in rows]
    assert kinds == ["text", "function_call", "function_call", "function_response", "function_response", "text"]
    assert all(row.run_id == result.run_id for row in rows)
    run = await session.get(AgentRun, result.run_id)
    assert run.steps == 2
    assert run.input_tokens == 13
    assert run.output_tokens == 5
    assert len(run.call_usage) == 2
    assert run.call_usage[0]["input"] == 8


@pytest.mark.asyncio
async def test_an_empty_final_response_is_retried_then_rejected(session):
    empty = SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(parts=[]))], usage_metadata=None, text=None)
    gemini = FakeGemini([empty, empty])
    result = await run_agent(
        session=session,
        agent=agent_with("get_current_datetime"),
        settings=make_settings(),
        registry=registry_with_clock(),
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="Say something.",
        task=None,
        context=None,
        trigger="chat",
    )
    assert result.reply == "I could not produce a reply for this request. Please try again."
    assert len(gemini.calls) == 2
    rows = list((await session.execute(select(Message).where(Message.role == "model"))).scalars())
    assert [row.content["text"] for row in rows] == [result.reply]


@pytest.mark.asyncio
async def test_a_run_stops_at_the_input_token_budget(session):
    huge = SimpleNamespace(
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(text=None, function_call=SimpleNamespace(name="get_current_datetime", args={}, id="a"))]))],
        usage_metadata=SimpleNamespace(prompt_token_count=60000, candidates_token_count=2, thoughts_token_count=10, cached_content_token_count=4),
        text=None,
    )
    gemini = FakeGemini([huge, text_response("This should not be called.")])
    result = await run_agent(
        session=session,
        agent=agent_with("get_current_datetime"),
        settings=make_settings(),
        registry=registry_with_clock(),
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="Keep reading.",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 1
    assert "input token budget" in result.reply
    run = await session.get(AgentRun, result.run_id)
    assert run.thinking_tokens == 10
    assert run.cached_tokens == 4
    assert run.call_usage[0]["thinking"] == 10


@pytest.mark.asyncio
async def test_text_beside_a_tool_call_is_not_the_reply(session):
    call = SimpleNamespace(name="get_current_datetime", args={}, id="a")
    mixed = SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=SimpleNamespace(
                    parts=[
                        SimpleNamespace(text="My previous attempt failed because I used the wrong tool.", function_call=None),
                        SimpleNamespace(text=None, function_call=call),
                    ]
                )
            )
        ],
        usage_metadata=SimpleNamespace(prompt_token_count=4, candidates_token_count=2),
        text=None,
    )
    gemini = FakeGemini([mixed, text_response("It is Monday.")])
    result = await run_agent(
        session=session,
        agent=agent_with("get_current_datetime"),
        settings=make_settings(),
        registry=registry_with_clock(),
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="What time is it?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert result.reply == "It is Monday."
    rows = list((await session.execute(select(Message).order_by(Message.seq))).scalars())
    visible = [row.content.get("text") for row in rows if row.type == "text" and row.role == "model"]
    assert visible == ["It is Monday."]
    assert any(row.type == "aside" for row in rows)


@pytest.mark.asyncio
async def test_a_tool_exception_is_returned_and_the_loop_continues(session):
    registry = Registry()

    async def broken(ctx):
        raise RuntimeError("the clock is down")

    registry.register(
        ToolSpec(
            name="get_current_datetime",
            description="clock",
            parameters={"type": "object", "properties": {}},
            implementation=broken,
        )
    )
    from tests.fakes import call_response

    gemini = FakeGemini(
        [
            call_response("get_current_datetime", {}, "c1"),
            text_response("The clock failed, so I stopped there."),
        ]
    )
    result = await run_agent(
        session=session,
        agent=agent_with("get_current_datetime"),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="What time is it?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert result.status == "completed"
    saved = list((await session.execute(select(Message).where(Message.type == "function_response"))).scalars())
    assert saved[0].content["result"]["error"] == "the clock is down"
    assert "clock failed" in result.reply


@pytest.mark.asyncio
async def test_a_conversation_from_another_company_is_rejected(session):
    await seed_companies(session)
    conversation = await create_conversation(
        session,
        customer_id="acme_test",
        agent_name="office-assistant",
        user_id="dana",
        trigger="chat",
        title="Acme",
    )
    await session.commit()
    with pytest.raises(LookupError, match="Conversation not found"):
        await run_agent(
            session=session,
            agent=agent_with("get_current_datetime"),
            settings=make_settings(),
            registry=registry_with_clock(),
            gemini=FakeGemini([text_response("no")]),
            agents={},
            conversation_id=conversation.id,
            customer_id="beta_test",
            user_id="dana",
            message="Hello",
            task=None,
            context=None,
            trigger="chat",
        )


@pytest.mark.asyncio
async def test_gemini_retries_rate_limits_then_fails_cleanly(monkeypatch):
    monkeypatch.setattr("app.llm.gemini_client.asyncio.sleep", _asleep)
    client = GeminiClient(make_settings(gemini_api_key="test"))
    flaky = _Flaky([RateLimit("slow"), RateLimit("slow"), ServerError("still down")])
    client._client = flaky
    with pytest.raises(ServerError):
        await client.generate(
            model="gemini-2.5-flash",
            system_instruction="rules",
            contents=[],
            declarations=[],
            temperature=0,
        )
    assert flaky.calls == 3

    client = GeminiClient(make_settings(gemini_api_key="test"))
    once = _Flaky([RuntimeError("bad request")])
    client._client = once
    with pytest.raises(RuntimeError, match="bad request"):
        await client.generate(
            model="gemini-2.5-flash",
            system_instruction="rules",
            contents=[],
            declarations=[],
            temperature=0,
        )
    assert once.calls == 1


class _Flaky:
    def __init__(self, errors: list[Exception]) -> None:
        self.errors = list(errors)
        self.calls = 0
        self.aio = self
        self.models = self

    async def generate_content(self, **kwargs):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return SimpleNamespace(text="ok")


async def _asleep(_seconds: float) -> None:
    return None
