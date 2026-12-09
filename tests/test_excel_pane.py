"""Excel client tools run in the task pane (a fake one here): reading, writing and undoing a write."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select

from app.core import client_actions
from app.db.models import Approval, ChangeRecord, Message
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_word_pane import (
    WORD, _all, _answer, _chat, _next_action, _poll, _run, _send, _setup, _tool_result,
)

pytestmark = pytest.mark.asyncio

BOOK = "https://x/Budget.xlsx"
EXCEL = {"host": "Excel", "tracking": False, "comments": False, "document": BOOK}
WRITE = {"sheet": "Sheet1", "address": "A1:B1", "values": [["Total", "=SUM(B2:B9)"]]}
BEFORE = {"values": [["Sum", 5]], "formulas": [["Sum", 5]]}
AFTER = {"values": [["Total", 40]], "formulas": [["Total", "=SUM(B2:B9)"]]}
WRITTEN = {"applied": True, "title": "Budget.xlsx", "before": BEFORE, **AFTER}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(client_actions, "POLL_SECONDS", 0.02)


def _rules(decision):
    return {"rules": [{"match": {"tool": "excel_write"}, "decision": decision}]}


def _declared(gemini) -> set[str]:
    return {spec.name for spec in gemini.calls[0]["declarations"]}


@pytest.mark.parametrize("pane, offered", [(EXCEL, True), (WORD, False), (None, False)])
async def test_excel_tools_are_only_offered_from_an_excel_pane(api, pane, offered):
    client, application = api
    headers = await _setup(application)
    chat = await _chat(client, headers)
    gemini = application.state.gemini = FakeGemini([text_response("Hello.")])
    await _send(client, headers, chat, pane)
    declared = _declared(gemini)
    assert ({"excel_read", "excel_write"} <= declared) is offered
    assert ("excel_read" in declared) is offered
    assert ("never overwrite formulas" in gemini.calls[0]["system_instruction"]) is offered
    if offered:
        assert "word_read" not in declared


async def test_a_read_is_paged_by_the_shaper_limits(api):
    client, application = api
    headers = await _setup(application)
    chat = await _chat(client, headers)
    gemini = application.state.gemini = FakeGemini([call_response("excel_read", {"scope": "used"}), text_response("Read.")])
    page = {
        "sheets": ["Sheet1", "Costs"], "sheet": "Sheet1", "address": "Sheet1!A1:B2", "total_rows": 900,
        "values": [["x" * 900, ""], ["", ""]], "formulas": [["x" * 900, ""], ["", ""]], "next_start": 3,
    }
    _done, asked = await _run(client, headers, chat, [page], EXCEL)
    settings = application.state.settings
    assert asked[0]["args"]["limit"] == settings.tool_result_max_items
    assert asked[0]["args"]["max_chars"] == settings.tool_result_max_chars - 1000
    read = gemini.calls[-1]["contents"][-1].parts[0].function_response.response
    assert read["next_start"] == 3 and read["sheets"] == ["Sheet1", "Costs"]
    assert read["values"] == page["values"]  # empty cells keep their places, long text stays whole


async def test_a_write_runs_and_its_record_holds_before_and_after(api):
    client, application = api
    headers = await _setup(application)  # the default policy
    chat = await _chat(client, headers)
    gemini = application.state.gemini = FakeGemini([call_response("excel_write", WRITE), text_response("Done.")])
    _done, asked = await _run(client, headers, chat, [WRITTEN], EXCEL)
    assert asked[0]["tool"] == "excel_write" and asked[0]["args"] == WRITE
    assert "'before'" not in _tool_result(gemini)
    (change,) = await _all(application, ChangeRecord)
    assert change.reversible and change.revert_path == BOOK
    assert change.before["formulas"] == BEFORE["formulas"] and change.after["formulas"] == AFTER["formulas"]
    assert change.path == "Budget.xlsx · Sheet1!A1:B1"
    assert await _all(application, Approval) == []


@pytest.mark.parametrize("args, why", [
    ({"sheet": "S", "address": "A1:A501", "values": [[1]] * 501}, "at most 500"),
    ({"sheet": "S", "address": "A1:B2", "values": [[1, 2]]}, "2 rows of 2"),
])
async def test_a_write_over_the_limit_or_of_another_shape_is_refused(api, args, why):
    client, application = api
    headers = await _setup(application, _rules("auto"))
    chat = await _chat(client, headers)
    gemini = application.state.gemini = FakeGemini([call_response("excel_write", args), text_response("No.")])
    # More than ten rows would wait for approval; the write is refused before that too.
    await _send(client, headers, chat, EXCEL)
    assert why in _tool_result(gemini)
    assert await _all(application, ChangeRecord) == [] and await _all(application, Approval) == []


async def test_a_blocked_write_never_reaches_the_pane(api):
    client, application = api
    headers = await _setup(application, _rules("block"))
    chat = await _chat(client, headers)
    application.state.gemini = FakeGemini([call_response("excel_write", WRITE), text_response("Not allowed.")])
    await _send(client, headers, chat, EXCEL)
    assert await _all(application, ChangeRecord) == [] and await _all(application, Approval) == []


async def test_a_write_that_needs_approval_is_applied_by_the_pane_after_it(api):
    client, application = api
    headers = await _setup(application, _rules("approve"))
    chat = await _chat(client, headers)
    application.state.gemini = FakeGemini([call_response("excel_write", WRITE), text_response("Waiting.")])
    current = '[["Sum",5]]'
    done, asked = await _run(client, headers, chat, [{"current": current, "title": "Budget.xlsx"}], EXCEL)
    assert asked[0]["tool"] == "excel_probe"
    (approval_id,) = done["pending_approvals"]
    assert (await client.post(f"/staff/approvals/{approval_id}/approve", headers=headers, json={"edits": {}})).status_code == 200
    action = (await client.post(f"/addin/approvals/{approval_id}/start", headers=headers, json={"document": BOOK})).json()
    assert action["args"] == {**WRITE, "_expect": current}
    assert (await _answer(client, headers, action, WRITTEN)).status_code == 200
    (approval,) = await _all(application, Approval)
    assert approval.status == "executed" and "before" not in approval.result
    (change,) = await _all(application, ChangeRecord)
    assert change.reversible and change.before["formulas"] == BEFORE["formulas"]


async def _written(client, application):
    headers = await _setup(application)
    chat = await _chat(client, headers)
    application.state.gemini = FakeGemini([call_response("excel_write", WRITE), text_response("Done.")])
    await _run(client, headers, chat, [WRITTEN], EXCEL)
    (card,) = [row for row in await _all(application, Message) if row.type == "changes"]
    return headers, chat, card.id


async def _reject(client, headers, chat, card, answer, pane=EXCEL):
    """Press Reject while a fake pane answers the restore, if it is asked."""
    body = {"client": pane} if pane else None
    running = asyncio.create_task(client.post(f"/staff/changes/{card}/reject", headers=headers, json=body))
    asked = None
    if answer is not None:
        asked = await _next_action(client, headers, chat)
        assert (await _answer(client, headers, asked, answer)).status_code == 200
    response = await running
    assert response.status_code == 200, response.text
    return response.json()["content"], asked


async def test_reject_restores_through_the_pane(api):
    client, application = api
    headers, chat, card = await _written(client, application)
    content, asked = await _reject(client, headers, chat, card, {"restored": True})
    assert asked["tool"] == "excel_restore"
    assert asked["args"] == {
        "sheet": "Sheet1", "address": "A1:B1", "formulas": BEFORE["formulas"], "expect": AFTER["formulas"],
    }
    assert content["decision"] == "rejected" and content["items"][0]["outcome"] == "reverted"
    (change,) = await _all(application, ChangeRecord)
    assert change.status == "reverted"


async def test_reject_is_refused_when_the_cells_changed_since(api):
    client, application = api
    headers, chat, card = await _written(client, application)
    content, _asked = await _reject(client, headers, chat, card, {"conflict": True})
    item = content["items"][0]
    assert item["outcome"] == "conflict" and "Excel's Undo or version history" in item["note"]
    (change,) = await _all(application, ChangeRecord)
    assert change.status == "revert_conflict"


@pytest.mark.parametrize("pane", [None, {**EXCEL, "document": "https://x/Other.xlsx"}, EXCEL])
async def test_reject_is_refused_without_the_pane_on_that_workbook(api, monkeypatch, pane):
    from app.tools import excel_pane

    monkeypatch.setattr(excel_pane, "REVERT_WAIT", 0.1)  # the matching pane never answers: it is closed
    client, application = api
    headers, chat, card = await _written(client, application)
    content, _asked = await _reject(client, headers, chat, card, None, pane)
    item = content["items"][0]
    assert item["outcome"] == "failed" and "can't be undone automatically" in item["note"]
    assert "decision" not in content  # it can be rejected again from the right pane
    (change,) = await _all(application, ChangeRecord)
    assert change.status == "applied"
    assert (await _poll(client, headers, chat))["client_actions"] == []
