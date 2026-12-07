"""Outlook write tools against a fake Graph API: approval, exactly-once execution, visitors, calendar."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.connectors import microsoft_graph
from app.connectors.microsoft_graph import GraphClient
from app.core.approvals import execute_approval, summarize_action
from app.core.registry import Registry
from app.core.runner import run_agent
from app.db.models import Approval, ChangeRecord
from app.tools import outlook_write
from tests.conftest import make_settings
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_runner import agent_with

pytestmark = pytest.mark.parents("plant")

TOOLS = (
    "outlook_send_email", "outlook_reply_email", "outlook_create_draft",
    "outlook_create_event", "outlook_update_event", "outlook_cancel_event",
)


class FakeResponse:
    def __init__(self, data: dict):
        self.status_code, self.content, self._data = 200, b"{}", data

    def json(self):
        return self._data


@pytest.fixture
def graph(monkeypatch):
    calls: list[tuple[str, str, dict]] = []

    def request(method, url, json=None, headers=None, **_):
        calls.append((method, url.replace(microsoft_graph.GRAPH, ""), json))
        return FakeResponse({"id": "new-1"})

    monkeypatch.setattr(microsoft_graph.httpx, "request", request)
    monkeypatch.setattr(GraphClient, "configured", lambda self: True)
    monkeypatch.setattr(GraphClient, "_principal", lambda self: "/me")
    monkeypatch.setattr(GraphClient, "_access_token", lambda self: "token")
    return calls


def _registry() -> Registry:
    registry = Registry()
    outlook_write.register(registry)
    return registry


async def _run(session, registry, gemini, user_id="staff-1"):
    agent = agent_with(*TOOLS)
    result = await run_agent(
        session=session, agent=agent, settings=make_settings(timezone="Asia/Jerusalem"), registry=registry,
        gemini=gemini, agents={"office-assistant": agent}, conversation_id=None, customer_id="plant",
        user_id=user_id, message="Do it", task=None, context=None, trigger="chat",
    )
    return result, agent


async def _approve(session, registry, gemini, agent, approval_id):
    approval = await session.get(Approval, approval_id)
    return await execute_approval(
        session, approval, decided_by="dana", registry=registry,
        settings=make_settings(timezone="Asia/Jerusalem"), gemini=gemini, agents={"office-assistant": agent},
    )


@pytest.mark.asyncio
async def test_send_waits_for_approval_then_runs_exactly_once(session, graph):
    registry = _registry()
    args = {"to": "a@x.test, b@x.test", "subject": "Quote", "body": "Full text of the quote.", "cc": "c@x.test"}
    gemini = FakeGemini([call_response("outlook_send_email", args, "s1"), text_response("Waiting.")])
    result, agent = await _run(session, registry, gemini)
    assert graph == []  # nothing sent before approval
    assert len(result.pending_approvals) == 1
    approval = await session.get(Approval, result.pending_approvals[0])
    for needed in ("a@x.test", "b@x.test", "c@x.test", "Quote", "Full text of the quote."):
        assert needed in approval.summary

    done = await _approve(session, registry, gemini, agent, approval.id)
    again = await _approve(session, registry, gemini, agent, approval.id)
    assert done.status == again.status == "executed"
    assert [(m, p) for m, p, _ in graph] == [("POST", "/me/sendMail")]
    message = graph[0][2]["message"]
    assert [r["emailAddress"]["address"] for r in message["toRecipients"]] == ["a@x.test", "b@x.test"]
    assert message["body"]["content"] == "Full text of the quote."

    change = (await session.scalars(select(ChangeRecord).where(ChangeRecord.tool == "outlook_send_email"))).one()
    assert change.reversible is False and change.revert_path is None


@pytest.mark.asyncio
async def test_reply_and_draft_use_the_right_graph_calls(session, graph):
    registry = _registry()
    gemini = FakeGemini([
        call_response("outlook_reply_email", {"message_id": "m/1", "body": "Thanks", "reply_all": True}, "r1"),
        call_response("outlook_create_draft", {"to": "a@x.test", "subject": "Hi", "body": "Draft"}, "r2"),
        text_response("Waiting."),
    ])
    result, agent = await _run(session, registry, gemini)
    assert len(result.pending_approvals) == 2 and graph == []
    for approval_id in result.pending_approvals:
        await _approve(session, registry, gemini, agent, approval_id)
    assert ("POST", "/me/messages/m%2F1/replyAll", {"comment": "Thanks"}) in graph
    assert any(path == "/me/messages" and body["subject"] == "Hi" for _, path, body in graph)


@pytest.mark.asyncio
async def test_visitors_are_not_offered_the_tools(session, graph):
    gemini = FakeGemini([text_response("Hello.")])
    await _run(session, _registry(), gemini, user_id=None)
    assert not {spec.name for spec in gemini.calls[0]["declarations"]} & set(TOOLS)
    assert graph == []


@pytest.mark.asyncio
async def test_calendar_create_update_cancel(session, graph):
    registry = _registry()
    gemini = FakeGemini([
        call_response("outlook_create_event", {
            "subject": "Kickoff", "start": "2026-12-10T10:00:00", "end": "2026-12-10T11:00:00",
            "attendees": "a@x.test", "location": "Room 2"}, "e1"),
        call_response("outlook_update_event", {"event_id": "ev1", "start": "2026-12-10T12:00:00", "end": "2026-12-10T13:00:00"}, "e2"),
        call_response("outlook_cancel_event", {"event_id": "ev1", "comment": "Sorry"}, "e3"),
        text_response("Waiting."),
    ])
    result, agent = await _run(session, registry, gemini)
    assert len(result.pending_approvals) == 3 and graph == []
    for approval_id in result.pending_approvals:
        assert (await _approve(session, registry, gemini, agent, approval_id)).status == "executed"
    created, updated, cancelled = graph
    assert created[:2] == ("POST", "/me/events")
    assert created[2]["start"] == {"dateTime": "2026-12-10T10:00:00", "timeZone": "Asia/Jerusalem"}
    assert created[2]["attendees"][0]["emailAddress"]["address"] == "a@x.test"
    assert updated[:2] == ("PATCH", "/me/events/ev1") and "subject" not in updated[2]
    assert cancelled == ("POST", "/me/events/ev1/cancel", {"comment": "Sorry"})


def test_event_card_shows_the_details():
    text = summarize_action("outlook_create_event", {
        "subject": "Kickoff", "start": "2026-12-10T10:00:00", "end": "2026-12-10T11:00:00",
        "attendees": "a@x.test", "location": "Room 2", "body": "Agenda here"})
    for needed in ("Kickoff", "2026-12-10T10:00:00", "a@x.test", "Room 2", "Agenda here"):
        assert needed in text


@pytest.mark.asyncio
async def test_a_failed_change_record_after_an_unrevertible_write_is_logged_and_shown(session, graph, monkeypatch, caplog):
    from app.db.models import Message

    registry = _registry()
    args = {"to": "a@x.test", "subject": "Quote", "body": "Text"}
    gemini = FakeGemini([call_response("outlook_send_email", args, "s1"), text_response("Waiting.")])
    result, agent = await _run(session, registry, gemini)

    def broken(*_args, **_kwargs):
        raise RuntimeError("database refused the record")

    monkeypatch.setattr("app.core.changes.ChangeRecord", broken)
    done = await _approve(session, registry, gemini, agent, result.pending_approvals[0])
    assert done.status == "executed" and len(graph) == 1  # the send happened
    assert any(r.levelname == "ERROR" and "record a change" in r.getMessage() for r in caplog.records)
    notices = (await session.scalars(select(Message).where(Message.type == "notice"))).all()
    assert any("could not be recorded" in m.content["text"] for m in notices)
