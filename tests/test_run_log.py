"""A run stores every Gemini call, tool summary, and runner decision."""

from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import select

from app.core.registry import Registry, ToolSpec
from app.core.run_log import costs_by_model, redact, summarize_tool
from app.core.runner import run_agent
from app.db.models import GeminiCall, ModelPrice, PromptVersion, RunEvent, ToolCallRecord
from app.review.export import export_review
from tests.conftest import make_settings
from tests.fakes import FakeGemini, call_response, text_response
from tests.support.factory import seed_companies
from tests.test_runner import agent_with


@pytest.mark.asyncio
async def test_a_run_records_each_call_the_tool_and_the_extra_call(session):
    await seed_companies(session)

    async def search(ctx, **kwargs):
        return {
            "items": [
                {
                    "name": "policy.pdf",
                    "date": "2026-08-01",
                    "parent": "My Drive",
                    "matched_because": "Matched in the name.",
                }
            ]
        }

    registry = Registry()
    registry.register(ToolSpec(
        name="search_items",
        description="Search notes",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": []},
        implementation=search,
    ))
    agent = replace(agent_with("search_items"), model="gemini-2.5-flash-lite")
    gemini = FakeGemini([
        text_response("I will search the Drive again."),
        call_response("search_items", {"query": "policy"}),
        text_response("The policy is on file."),
    ])
    result = await run_agent(
        session=session,
        agent=agent,
        settings=make_settings(),
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="acme_test",
        user_id="dana",
        message="Find the policy",
        task=None,
        context=None,
        trigger="chat",
    )
    calls = list(
        (await session.execute(select(GeminiCall).where(GeminiCall.run_id == result.run_id).order_by(GeminiCall.call_number))).scalars().all()
    )
    assert [call.call_number for call in calls] == [1, 2, 3]
    assert all(call.compacted_history == "" for call in calls)
    assert calls[0].response_kind == "text"
    assert calls[0].model == "gemini-2.5-flash"  # the company's model, not the agent's
    assert costs_by_model(calls)[0]["model"] == "gemini-2.5-flash"
    assert costs_by_model(calls)[0]["cost"] is not None
    assert calls[1].trigger == "announced_action"
    assert calls[1].system_note == "You said you would do search the Drive again. Do it now, or give your final answer."
    assert calls[1].response_kind == "function calls"
    assert calls[0].thinking_tokens == 0
    assert calls[0].cached_tokens == 0
    assert calls[0].temperature is None
    assert calls[0].thinking_budget is None
    assert calls[0].tool_mode == "automatic_function_calling_disabled"
    assert calls[0].finish_reason == "not returned"
    assert calls[0].safety == []
    assert calls[0].page_context_chars == 0
    assert calls[0].cost is not None
    assert calls[0].rules_hash
    assert calls[1].rules_hash == calls[0].rules_hash
    versions = list((await session.execute(select(PromptVersion))).scalars().all())
    assert any(version.kind == "tool" and version.name == "search_items" for version in versions)
    tools = list((await session.execute(select(ToolCallRecord).where(ToolCallRecord.run_id == result.run_id))).scalars().all())
    assert tools[0].name == "search_items"
    assert tools[0].summary["count"] == 1
    assert tools[0].summary["items"][0]["matched"] == "name"
    assert tools[0].summary["hebrew_query"] is False
    assert tools[0].summary["expansion"] == []
    assert tools[0].error is None
    events = list(
        (await session.execute(select(RunEvent).where(RunEvent.run_id == result.run_id).order_by(RunEvent.seq))).scalars().all()
    )
    assert any(event.kind == "extra_call" and event.detail["trigger"] == "announced_action" for event in events)
    assert any(event.kind == "final_reply" and event.detail["source"] == "gemini" for event in events)
    price = await session.get(ModelPrice, "gemini-2.5-flash")
    assert price is not None
    assert price.input_per_million == 0.30
    lite = await session.get(ModelPrice, "gemini-2.5-flash-lite")
    assert lite is not None and lite.input_per_million == 0.10 and lite.output_per_million == 0.40
    embedding = await session.get(ModelPrice, "gemini-embedding-001")
    assert embedding is not None and embedding.input_per_million == 0.15 and embedding.output_per_million == 0.0
    report = await export_review(session, customer_id="acme_test", conversation_ids=[result.conversation_id])
    assert "Find the policy" in report
    assert "The policy is on file." in report
    assert "announced_action" in report
    assert "not recorded" not in report


@pytest.mark.asyncio
async def test_a_later_run_stores_the_compacted_history_text(session):
    await seed_companies(session)

    async def search(ctx, **kwargs):
        return {
            "items": [
                {
                    "name": "policy.pdf",
                    "item_id": "policy-12345678",
                    "source": "drive",
                    "parent": "My Drive",
                    "date": "2026-08-01",
                    "matched_because": "Matched in the name.",
                }
            ]
        }

    registry = Registry()
    registry.register(ToolSpec(
        name="search_items",
        description="Search notes",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": []},
        implementation=search,
    ))
    agent = replace(agent_with("search_items"), model="gemini-2.5-flash")
    first = await run_agent(
        session=session,
        agent=agent,
        settings=make_settings(),
        registry=registry,
        gemini=FakeGemini([
            call_response("search_items", {"query": "policy"}),
            text_response("The policy is on file."),
        ]),
        agents={},
        conversation_id=None,
        customer_id="acme_test",
        user_id="dana",
        message="Find the policy",
        task=None,
        context=None,
        trigger="chat",
    )
    second = await run_agent(
        session=session,
        agent=agent,
        settings=make_settings(),
        registry=registry,
        gemini=FakeGemini([text_response("It is the policy file.")]),
        agents={},
        conversation_id=first.conversation_id,
        customer_id="acme_test",
        user_id="dana",
        message="What was that file?",
        task=None,
        context=None,
        trigger="chat",
    )
    calls = list(
        (await session.execute(select(GeminiCall).where(GeminiCall.run_id == second.run_id).order_by(GeminiCall.call_number))).scalars().all()
    )
    assert len(calls) == 1
    assert calls[0].compacted_history is not None
    assert "policy.pdf | drive | My Drive | 2026-08-01 | policy-12345678" in calls[0].compacted_history
    report = await export_review(session, customer_id="acme_test", conversation_ids=[second.conversation_id])
    assert "policy.pdf | drive | My Drive | 2026-08-01 | policy-12345678" in report
    assert "not recorded" not in report


def test_a_search_summary_keeps_both_term_sets():
    summary = summarize_tool(
        "search_items_gmail",
        {"query": "car insurance"},
        {
            "searches": [
                {"terms": "car insurance", "items": [{"name": "ticket", "matched_because": "Matched only in the full text."}]},
                {"terms": "ביטוח OR פוליסה", "items": [{"name": "policy", "matched_because": "Matched in the name."}]},
            ],
            "expanded_terms": ["ביטוח", "פוליסה"],
        },
    )
    assert summary["sets"][0]["terms"] == "car insurance"
    assert summary["sets"][1]["terms"] == "ביטוח OR פוליסה"
    assert summary["expansion"] == ["ביטוח", "פוליסה"]
    assert summary["hebrew_query"] is True
    assert summary["count"] == 2


def test_redaction_hides_a_key_and_a_password():
    cleaned = redact("token=abc123456789 password: hunter2 and AIzaSyabcdefghijklmnopqrstuvwxyz")
    assert "abc123456789" not in cleaned
    assert "hunter2" not in cleaned
    assert "AIzaSy" not in cleaned
    assert "[redacted]" in cleaned


def test_a_full_read_summary_uses_the_whole_file_as_its_range():
    summary = summarize_tool("read_item_drive", {}, {"name": "notes.txt", "text": "hello"})
    assert summary == {
        "name": "notes.txt",
        "start": 0,
        "end": 5,
        "total_characters": 5,
        "truncated": False,
        "continue_from": None,
    }
