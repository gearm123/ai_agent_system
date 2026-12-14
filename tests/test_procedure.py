"""Runner procedure: retries, several tools in one step, and conversation ownership."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.registry import Registry, ToolSpec
from app.core.runner import run_agent, strip_reply
from app.db.models import AgentRun, Message
from app.db.repositories import create_conversation
from app.llm.gemini_client import GeminiClient
from tests.conftest import make_settings
from tests.fakes import FakeGemini, RateLimit, ServerError, call_response, text_response
from tests.support.factory import seed_companies
from tests.test_runner import agent_with, registry_with_clock

pytestmark = pytest.mark.parents("plant")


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
        usage_metadata=SimpleNamespace(prompt_token_count=150000, candidates_token_count=2, thoughts_token_count=10, cached_content_token_count=4),
        text=None,
    )
    gemini = FakeGemini([huge, text_response("From what I read: 5e-5.")])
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
    assert len(gemini.calls) == 2
    assert "no more tools" in gemini.calls[1]["system_instruction"]
    assert result.reply == "From what I read: 5e-5."
    run = await session.get(AgentRun, result.run_id)
    assert run.thinking_tokens == 10
    assert run.cached_tokens == 4
    assert run.call_usage[0]["thinking"] == 10


@pytest.mark.asyncio
async def test_a_promise_continues_the_run_once(session):
    gemini = FakeGemini([
        text_response("I will search the Drive again with a broader query."),
        text_response("Nothing else in Drive matches."),
    ])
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
        message="Find the lease.",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 2
    assert result.reply == "Nothing else in Drive matches."
    assert "You said you would do search the Drive again with a broader query." in gemini.calls[1]["system_instruction"]
    assert "Do it now, or give your final answer." in gemini.calls[1]["system_instruction"]
    rows = list((await session.execute(select(Message).where(Message.role == "model"))).scalars())
    assert [row.type for row in rows] == ["aside", "text"]
    assert rows[1].content["text"] == result.reply


@pytest.mark.asyncio
async def test_a_promise_with_words_in_between_continues_once(session):
    gemini = FakeGemini([
        text_response("I will now try to read autoNotes4.pdf."),
        text_response("The policy number is 4401."),
    ])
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
        message="What is the policy number?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 2
    assert "try to read autoNotes4.pdf" in gemini.calls[1]["system_instruction"]
    assert result.reply == "The policy number is 4401."


@pytest.mark.asyncio
async def test_an_offer_to_read_continues_once(session):
    gemini = FakeGemini([
        text_response("Please let me know if you would like me to read any of these notebooks."),
        text_response("The notebook uses a dice loss."),
    ])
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
        message="Find my thesis notebook",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 2
    assert "read any of these notebooks" in gemini.calls[1]["system_instruction"]
    assert result.reply == "The notebook uses a dice loss."


@pytest.mark.asyncio
async def test_an_absence_without_a_search_gets_one_more_call(session):
    gemini = FakeGemini([
        text_response("I cannot find a policy number."),
        text_response("The policy number is 4401."),
    ])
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
        message="What is my car insurance policy number?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 2
    assert "You haven't searched yet. Search the relevant sources first, then answer." in gemini.calls[1]["system_instruction"]
    assert result.reply == "The policy number is 4401."


@pytest.mark.asyncio
async def test_an_absence_after_a_search_is_the_reply(session):
    async def search(ctx, **kwargs):
        return {"items": [{"name": "policy.pdf", "matched_because": "Matched in the name."}]}

    registry = Registry()
    registry.register(ToolSpec(
        name="search_items_notes",
        description="Search",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        implementation=search,
    ))
    gemini = FakeGemini([
        call_response("search_items_notes", {"query": "policy"}),
        text_response("I cannot find a policy number."),
        text_response("This should not be called."),
    ])
    result = await run_agent(
        session=session,
        agent=agent_with("search_items_notes"),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="What is my car insurance policy number?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 2
    assert result.reply == "I cannot find a policy number."


@pytest.mark.asyncio
async def test_not_found_inside_the_wording_is_not_an_absence(session):
    gemini = FakeGemini([
        text_response("The policy number was not found."),
        text_response("This should not be called."),
    ])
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
        message="What is my car insurance policy number?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 1
    assert result.reply == "The policy number was not found."


@pytest.mark.asyncio
async def test_a_hebrew_absence_without_a_search_gets_one_more_call(session):
    gemini = FakeGemini([
        text_response("לא מצאתי מספר פוליסה."),
        text_response("מספר הפוליסה הוא 4401."),
    ])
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
        message="מה מספר פוליסת ביטוח הרכב שלי?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 2
    assert "You haven't searched yet. Search the relevant sources first, then answer." in gemini.calls[1]["system_instruction"]
    assert result.reply == "מספר הפוליסה הוא 4401."


@pytest.mark.asyncio
async def test_a_read_counts_as_having_looked(session):
    async def read(ctx, **kwargs):
        return {"name": "thesis.ipynb", "text": "FileNotFoundError: the path was not found"}

    registry = Registry()
    registry.register(ToolSpec(
        name="read_item_drive",
        description="Read",
        parameters={"type": "object", "properties": {"item_id": {"type": "string"}}},
        implementation=read,
    ))
    gemini = FakeGemini([
        call_response("read_item_drive", {"item_id": "nb-12345678"}),
        text_response("I couldn't find a policy number. The notebook raises FileNotFoundError."),
        text_response("This should not be called."),
    ])
    result = await run_agent(
        session=session,
        agent=agent_with("read_item_drive"),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="What is my car insurance policy number?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 2
    assert "FileNotFoundError" in result.reply


@pytest.mark.asyncio
async def test_an_expanded_hebrew_search_is_not_retried(session):
    async def search(ctx, **kwargs):
        return {
            "searches": [
                {"terms": "car insurance", "items": [{"name": "ticket", "matched_because": "Matched only in the full text."}]},
                {"terms": "ביטוח OR פוליסה", "items": [{"name": "policy", "matched_because": "Matched only in the full text."}]},
            ],
            "expanded_terms": ["ביטוח", "פוליסה"],
        }

    registry = Registry()
    registry.register(ToolSpec(
        name="search_items_notes",
        description="Search",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        implementation=search,
    ))
    gemini = FakeGemini([
        call_response("search_items_notes", {"query": "car insurance"}),
        text_response("Both searches were only loose matches."),
        text_response("This should not be called."),
    ])
    result = await run_agent(
        session=session,
        agent=agent_with("search_items_notes"),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="What is my car insurance policy number?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 2
    assert "Retry the search with Hebrew terms" not in gemini.calls[1]["system_instruction"]
    assert result.reply == "Both searches were only loose matches."


@pytest.mark.asyncio
async def test_weak_searches_without_hebrew_are_retried_once(session):
    async def search(ctx, **kwargs):
        return {"items": [{"name": "notes.pdf", "matched_because": "Matched only in the full text."}]}

    registry = Registry()
    registry.register(ToolSpec(
        name="search_items_notes",
        description="Search",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        implementation=search,
    ))
    gemini = FakeGemini([
        call_response("search_items_notes", {"query": "apartment OR rental"}),
        text_response("I found a few loose matches."),
        text_response("Nothing in Hebrew either."),
    ])
    result = await run_agent(
        session=session,
        agent=agent_with("search_items_notes"),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="Find documents about my apartment or rental",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 3
    assert "Retry the search with Hebrew terms before answering." in gemini.calls[2]["system_instruction"]
    assert result.reply == "Nothing in Hebrew either."


@pytest.mark.asyncio
async def test_an_empty_find_in_a_file_is_retried_once(session, monkeypatch):
    async def find(ctx, **kwargs):
        return {"name": "train.py", "matches": []}

    async def drive_only(*args, **kwargs):
        return ["drive"]

    monkeypatch.setattr("app.core.runner.effective_sources", drive_only)

    registry = Registry()
    registry.register(ToolSpec(
        name="find_in_item_drive",
        description="Find",
        parameters={"type": "object", "properties": {"item_id": {"type": "string"}, "query": {"type": "string"}}},
        implementation=find,
    ))
    gemini = FakeGemini([
        call_response("find_in_item_drive", {"item_id": "nb-12345678", "query": "learning rate"}),
        text_response("I couldn't find the learning rate in the file."),
        text_response("I couldn't find the learning rate in the file."),
        text_response("This should not be called."),
    ])
    result = await run_agent(
        session=session,
        agent=agent_with("find_in_item_drive"),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="What learning rate does train.py use?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 3
    assert "A search inside the file found 0 matches for those words." in gemini.calls[2]["system_instruction"]
    assert result.reply == "I couldn't find the learning rate in the file."


@pytest.mark.asyncio
async def test_a_search_that_already_used_hebrew_is_not_retried(session):
    async def search(ctx, **kwargs):
        return {"items": []}

    registry = Registry()
    registry.register(ToolSpec(
        name="search_items_notes",
        description="Search",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        implementation=search,
    ))
    gemini = FakeGemini([
        call_response("search_items_notes", {"query": "דירה"}),
        text_response("I could not find a rental document."),
        text_response("This should not be called."),
    ])
    result = await run_agent(
        session=session,
        agent=agent_with("search_items_notes"),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="Find documents about my apartment or rental",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 2
    assert result.reply == "I could not find a rental document."


@pytest.mark.asyncio
async def test_an_offer_to_search_continues_once(session):
    gemini = FakeGemini([
        text_response("Would you like me to try searching with different keywords or in a different source?"),
        text_response("I searched again."),
    ])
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
        message="Find documents about my apartment or rental",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 2
    assert "try searching with different keywords or in a different source" in gemini.calls[1]["system_instruction"]
    assert result.reply == "I searched again."


@pytest.mark.asyncio
async def test_a_term_search_does_not_add_a_partial_read_line(session):
    async def find(ctx, **kwargs):
        return {
            "item_id": "file-1",
            "name": "thesis_pipeline.ipynb",
            "query": "loss function",
            "matches": [],
            "note": "0 matches for these terms; try other terms or read the file,",
            "text": "",
            "truncated": True,
            "continue_from": 0,
            "total_characters": 69324,
        }

    registry = Registry()
    registry.register(ToolSpec(
        name="find_in_item_notes",
        description="Find",
        parameters={"type": "object", "properties": {"item_id": {"type": "string"}, "query": {"type": "string"}}},
        implementation=find,
    ))
    gemini = FakeGemini([
        call_response("find_in_item_notes", {"item_id": "file-1", "query": "loss function"}),
        text_response("The notebook does not mention a loss function."),
    ])
    result = await run_agent(
        session=session,
        agent=agent_with("find_in_item_notes"),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="Which loss function?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert result.reply == "The notebook does not mention a loss function."
    assert "Based on characters" not in result.reply


@pytest.mark.asyncio
async def test_read_items_keeps_a_range_on_each_item(session):
    async def read_many(ctx, **kwargs):
        return {
            "items": [
                {
                    "item_id": "a",
                    "name": "one.txt",
                    "text": "a" * 100,
                    "truncated": True,
                    "continue_from": 100,
                    "total_characters": 400,
                    "note": "PARTIAL: read characters 0–100 of at least 400; say so or continue",
                },
                {
                    "item_id": "b",
                    "name": "two.txt",
                    "text": "full",
                    "total_characters": 4,
                },
            ]
        }

    registry = Registry()
    registry.register(ToolSpec(
        name="read_items_notes",
        description="Read",
        parameters={"type": "object", "properties": {"item_ids": {"type": "array"}}},
        implementation=read_many,
    ))
    gemini = FakeGemini([
        call_response("read_items_notes", {"item_ids": ["a", "b"]}),
        text_response("One file is longer."),
    ])
    result = await run_agent(
        session=session,
        agent=agent_with("read_items_notes"),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="Compare them.",
        task=None,
        context=None,
        trigger="chat",
    )
    assert "Based on characters 0–100 of 400 of one.txt." in result.reply
    assert "two.txt" not in result.reply.split("Based on characters", 1)[-1]


@pytest.mark.asyncio
async def test_a_partial_read_is_named_on_the_reply(session):
    async def read(ctx, **kwargs):
        return {
            "item_id": "file-1",
            "name": "thesis_pipeline.ipynb",
            "text": "x" * 100,
            "truncated": True,
            "continue_from": 100,
            "total_characters": 500,
        }

    registry = Registry()
    registry.register(ToolSpec(
        name="read_item_notes",
        description="Read",
        parameters={"type": "object", "properties": {"item_id": {"type": "string"}}},
        implementation=read,
    ))
    gemini = FakeGemini([
        call_response("read_item_notes", {"item_id": "file-1"}),
        text_response("The notebook prepares a dataset."),
    ])
    result = await run_agent(
        session=session,
        agent=agent_with("read_item_notes"),
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="What does the notebook do?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert result.reply == (
        "The notebook prepares a dataset.\n\n"
        "Based on characters 0–100 of 500 of thesis_pipeline.ipynb."
    )
    stored = list((await session.execute(select(Message).where(Message.role == "model", Message.type == "text"))).scalars())
    assert stored[-1].content["text"] == result.reply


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


@pytest.mark.asyncio
async def test_gemini_does_not_retry_when_the_credits_are_used_up(monkeypatch):
    monkeypatch.setattr("app.llm.gemini_client.asyncio.sleep", _asleep)
    client = GeminiClient(make_settings(gemini_api_key="test"))
    error = RuntimeError("402 RESOURCE_EXHAUSTED. Your prepayment credits are depleted.")
    error.code = 402
    broke = _Flaky([error])
    client._client = broke
    with pytest.raises(RuntimeError, match="credits are depleted"):
        await client.generate(
            model="gemini-2.5-flash", system_instruction="rules", contents=[], declarations=[], temperature=0
        )
    assert broke.calls == 1


@pytest.mark.asyncio
async def test_a_choice_between_items_is_not_an_offer_to_act(session):
    gemini = FakeGemini([
        text_response("Would you like me to read the PDF resume or the Google Doc resume?"),
        text_response("This second call should not happen."),
    ])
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
        message="Which resume should I use?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 1
    assert "PDF resume or the Google Doc resume" in result.reply


@pytest.mark.asyncio
async def test_an_inability_with_no_tools_asks_for_a_search(session):
    gemini = FakeGemini([
        text_response("I don't have access to Gmail."),
        text_response("The latest thread is the invoice from Alumco."),
    ])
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
        message="What did Alumco email me?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 2
    assert "You haven't searched yet. Search the relevant sources first, then answer." in gemini.calls[1]["system_instruction"]
    assert result.reply == "The latest thread is the invoice from Alumco."


@pytest.mark.asyncio
async def test_an_inability_that_is_not_absence_still_asks_for_a_search(session):
    gemini = FakeGemini([
        text_response("I'm unable to open the calendar."),
        text_response("The next meeting is on Monday."),
    ])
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
        message="When is my next meeting?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 2
    assert "Search your connected sources before answering." in gemini.calls[1]["system_instruction"]
    assert result.reply == "The next meeting is on Monday."


@pytest.mark.asyncio
async def test_the_orchestrator_is_not_sent_back_to_search(session):
    gemini = FakeGemini([
        text_response("I can't provide weather forecasts. My tools do not have access to real-time weather information."),
        text_response("This should not be called."),
    ])
    result = await run_agent(
        session=session,
        agent=replace(agent_with("get_current_datetime"), name="orchestrator"),
        settings=make_settings(),
        registry=registry_with_clock(),
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="What's the weather in Tel Aviv?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 1
    assert result.reply.startswith("I can't provide weather forecasts.")


@pytest.mark.asyncio
async def test_a_capability_limit_is_not_an_absence(session):
    gemini = FakeGemini([
        text_response("I can't look up weather. That is outside the assistants' capabilities."),
        text_response("This should not be called."),
    ])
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
        message="What's the weather in Tel Aviv?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 1
    assert "outside the assistants' capabilities" in result.reply


@pytest.mark.asyncio
async def test_an_absence_gets_at_most_one_extra_call(session):
    gemini = FakeGemini([
        text_response("I cannot find a policy number."),
        text_response("I cannot find a policy number."),
        text_response("This should not be called."),
    ])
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
        message="What is my car insurance policy number?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert len(gemini.calls) == 2
    assert result.reply == "I cannot find a policy number."


def test_a_visible_reply_drops_internal_and_drive_ids():
    from app.core.runner import _reply_ids

    token = _reply_ids.set({"nb-12345678"})
    try:
        cleaned = strip_reply("Opened notes.ipynb (nb-12345678) and item_2026-08-28_notebook_3 and 1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms.")
    finally:
        _reply_ids.reset(token)
    assert "nb-12345678" not in cleaned
    assert "item_2026-08-28_notebook_3" not in cleaned
    assert "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms" not in cleaned
    assert "notes.ipynb" in cleaned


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


@pytest.mark.asyncio
@pytest.mark.parametrize("absence", [
    "I don't have that information.",
    "I don't have information about specific launching locations on the website.",
    "I don't have that exact information on the website.",
])
async def test_a_website_absence_without_reading_a_page_is_retried_once(session, monkeypatch, absence):
    async def website_only(*args, **kwargs):
        return ["website"]

    monkeypatch.setattr("app.core.runner.effective_sources", website_only)

    async def search(ctx, **kwargs):
        return {"count": 0, "items": []}

    async def read(ctx, **kwargs):
        return {"name": "home", "text": "The first launch is Koh Samui."}

    def build():
        registry = Registry()
        for name, impl in (("search_items_website", search), ("read_item_website", read)):
            registry.register(ToolSpec(
                name=name,
                description=name,
                parameters={"type": "object", "properties": {"query": {"type": "string"}, "item_id": {"type": "string"}}},
                implementation=impl,
            ))
        return registry

    from app.agents.loader import load_agents
    from app.tools import register_all

    real = Registry()
    register_all(real)
    website_agent = load_agents(real)["website-assistant"]

    async def ask(gemini):
        return await run_agent(
            session=session,
            agent=website_agent,
            settings=make_settings(),
            registry=build(),
            gemini=gemini,
            agents={},
            conversation_id=None,
            customer_id="plant",
            user_id="staff-1",
            message="Where are you launching?",
            task=None,
            context=None,
            trigger="chat",
        )

    nudge = "Before saying it's not there, list the website's pages and read the most relevant one"
    gemini = FakeGemini([
        call_response("search_items_website", {"query": "launching השקה"}),
        text_response(absence),
        text_response("The first launch is Koh Samui."),
        text_response("This should not be called."),
    ])
    result = await ask(gemini)
    assert len(gemini.calls) == 3
    assert nudge in gemini.calls[2]["system_instruction"]
    assert result.reply == "The first launch is Koh Samui."

    gemini = FakeGemini([
        call_response("search_items_website", {"query": "launching השקה"}),
        call_response("read_item_website", {"item_id": "home"}),
        text_response(absence),
        text_response("This should not be called."),
    ])
    result = await ask(gemini)
    assert len(gemini.calls) == 3
    assert all(nudge not in call["system_instruction"] for call in gemini.calls)
    assert result.reply == absence


@pytest.mark.asyncio
@pytest.mark.parametrize("searched", [False, True])
async def test_asking_which_file_without_searching_is_retried_once(session, monkeypatch, searched):
    async def website_only(*args, **kwargs):
        return ["website"]

    monkeypatch.setattr("app.core.runner.effective_sources", website_only)

    async def search(ctx, **kwargs):
        return {"count": 2, "items": [{"name": "thesis_a"}, {"name": "thesis_b"}]}

    registry = Registry()
    registry.register(ToolSpec(
        name="search_items_website",
        description="search_items_website",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        implementation=search,
    ))

    from app.agents.loader import load_agents
    from app.tools import register_all

    real = Registry()
    register_all(real)

    question = "Which file do you mean?"
    responses = [text_response(question), text_response(question), text_response("This should not be called.")]
    if searched:
        responses.insert(0, call_response("search_items_website", {"query": "thesis השקה"}))
    gemini = FakeGemini(responses)
    result = await run_agent(
        session=session,
        agent=load_agents(real)["website-assistant"],
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="What does my thesis notebook say about the learning rate?",
        task=None,
        context=None,
        trigger="chat",
    )
    nudge = "Search your sources first. Only ask which one"
    assert len(gemini.calls) == 2
    assert (nudge in gemini.calls[1]["system_instruction"]) is not searched
    assert result.reply == question
