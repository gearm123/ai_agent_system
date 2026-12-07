"""Excel editing through a fake Graph workbook API: policy, before-snapshots, reject, conflicts, locked files."""

from __future__ import annotations

import re
from urllib.parse import unquote

import pytest
from sqlalchemy import select

from app.connectors.microsoft_excel import LOCKED, ExcelClient, ExcelLocked
from app.core.excel_changes import EXCEL_WRITE_TOOLS
from app.core.write_policy import decide_write
from app.db.models import ChangeRecord, CustomerConfig, User
from app.db.repositories import save_customer, sync_agents
from app.staff.sessions import open_staff_session
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_runner import agent_with

FILE = "b!me:01BOOK"
TOOLS = ("excel_list_worksheets", "excel_list_tables", "excel_read_range", "excel_read_table", *EXCEL_WRITE_TOOLS)


class FakeWorkbook(ExcelClient):
    """One workbook: Sheet1 cells, and a Clients table. Counts sessions and writes."""

    sheet: dict = {}
    cols: list = []
    rows: list = []
    locked = False
    writes = 0
    sessions: list = []
    log: list = []

    @classmethod
    def reset(cls) -> None:
        cls.sheet = {"C14": 1200, "B2": "Acme", "D3": "=B3*2", "B3": 5}
        cls.cols = ["Client", "Amount", "Status"]
        cls.rows = [["Acme", 1200, "Open"], ["Beta", 300, "Paid"]]
        cls.locked, cls.writes, cls.sessions, cls.log = False, 0, [], []

    def configured(self) -> bool:
        return True

    def my_drive(self) -> dict:
        return {"id": "b!me", "name": "OneDrive"}

    def metadata(self, drive_id, item_id):
        if item_id == "01SHEET":
            return {"id": item_id, "name": "notes.docx", "file": {}, "parentReference": {"id": "root"}}
        if item_id == "01SECRET":
            return {"id": item_id, "name": "Secret.xlsx", "file": {}, "parentReference": {"id": "elsewhere"}}
        return {"id": item_id, "name": "Clients.xlsx", "file": {}, "parentReference": {"id": "root"}}

    def _send(self, method, path, body=None, session_id=None, params=None):
        path = unquote(path)
        self.log.append((method, re.sub(r"^/drives/[^/]+/items/[^/]+/workbook", "", path)))
        if path.endswith("/createSession"):
            if self.locked:
                raise ExcelLocked(LOCKED)
            self.sessions.append("open")
            return {"id": "s1"}
        if path.endswith("/closeSession"):
            self.sessions.append("closed")
            return {}
        rng = re.search(r"range\(address='([A-Z]+[0-9]+)(?::([A-Z]+[0-9]+))?'\)", path)
        if rng:
            cells = self._cells(rng.group(1), rng.group(2) or rng.group(1))
            if method == "PATCH":
                assert session_id == "s1", "writes must run inside a session"
                for name, value in zip([c for line in cells for c in line], [v for line in body["formulas"] for v in line]):
                    self.sheet[name] = value
                FakeWorkbook.writes += 1
            grid = [[self.sheet.get(name, "") for name in line] for line in cells]
            values = [[(10 if isinstance(v, str) and v.startswith("=") else v) for v in line] for line in grid]
            return {"address": "Sheet1!" + rng.group(1) + (":" + rng.group(2) if rng.group(2) else ""), "values": values, "formulas": grid}
        if path.endswith("/tables/Clients/columns"):
            return {"value": [{"name": name, "index": i} for i, name in enumerate(self.cols)]}
        item = re.search(r"/tables/Clients/rows/itemAt\(index=(\d+)\)", path)
        if item:
            index = int(item.group(1))
            if method == "GET":
                if index >= len(self.rows):
                    raise RuntimeError("Microsoft Graph returned 404")
                return {"index": index, "values": [self.rows[index]]}
            if method == "PATCH":
                assert session_id == "s1"
                self.rows[index] = list(body["values"][0])
                FakeWorkbook.writes += 1
                return {}
            if method == "DELETE":
                assert session_id == "s1"
                del self.rows[index]
                FakeWorkbook.writes += 1
                return {}
        if path.endswith("/tables/Clients/rows/add"):
            assert session_id == "s1"
            self.rows.append(list(body["values"][0]))
            FakeWorkbook.writes += 1
            return {"index": len(self.rows) - 1, "values": [self.rows[-1]]}
        if path.endswith("/tables/Clients/rows"):
            return {"value": [{"index": i, "values": [row]} for i, row in enumerate(self.rows)]}
        if path.endswith("/worksheets"):
            return {"value": [{"name": "Sheet1", "position": 0, "visibility": "Visible"}]}
        if path.endswith("/tables"):
            return {"value": [{"name": "Clients", "showHeaders": True, "worksheet": {"name": "Sheet1"}}]}
        raise AssertionError(f"unexpected call {method} {path}")

    @staticmethod
    def _cells(first: str, last: str) -> list[list[str]]:
        from app.connectors.microsoft_excel import cell_names

        return cell_names(f"{first}:{last}")


@pytest.fixture
def workbook(monkeypatch):
    FakeWorkbook.reset()
    monkeypatch.setattr("app.tools.excel.ExcelClient", FakeWorkbook)
    monkeypatch.setattr("app.core.excel_changes.ExcelClient", FakeWorkbook)
    return FakeWorkbook


async def _staff(application, policy=None) -> dict:
    async with application.state.session_factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="acme", agents=["office-assistant"], sources=[])
        session.add(User(id="dana", customer_id="acme_test", name="dana", role="admin", allowed_agents=[]))
        session.add(CustomerConfig(customer_id="acme_test", write_policy=policy))
        await session.commit()
        token = await open_staff_session(session, user_id="dana", customer_id="acme_test", platform_admin=False)
    return {"X-Staff-Session": token}


async def _turn(client, application, headers, *calls: tuple[str, dict]) -> dict:
    application.state.agents["office-assistant"] = agent_with(*TOOLS, max_steps=10)
    application.state.gemini = FakeGemini([*(call_response(name, args, f"w{i}") for i, (name, args) in enumerate(calls)), text_response("Done.")])
    created = await client.post("/staff/conversations", headers=headers, json={"agent_name": "office-assistant"})
    url = f"/staff/conversations/{created.json()['id']}/messages"
    assert (await client.post(url, headers=headers, json={"agent_name": "office-assistant", "message": "Do it"})).status_code == 200
    return (await client.get(url, headers=headers)).json()


def _changes(thread: dict) -> dict:
    found = next((row for row in thread["messages"] if row["type"] == "changes"), None)
    assert found is not None, "no changes message was posted (was the change record saved?)"
    return found


async def _rows(application) -> list[ChangeRecord]:
    async with application.state.session_factory() as session:
        return list((await session.execute(select(ChangeRecord).order_by(ChangeRecord.created_at))).scalars())


UPDATE = ("excel_update_range", {"file_id": FILE, "sheet": "Sheet1", "address": "C14", "values": [[1450]]})
ROW = ("excel_update_table_row", {"file_id": FILE, "table": "Clients", "index": 0, "values": {"Amount": 1450, "Status": "Late"}})
ADD = ("excel_add_table_row", {"file_id": FILE, "table": "Clients", "values": {"Client": "Gamma", "Amount": 90}})


@pytest.mark.asyncio
async def test_an_update_runs_by_default_keeps_the_old_cells_and_reject_restores_them(api, workbook):
    client, application = api
    headers = await _staff(application)
    message = _changes(await _turn(client, application, headers, UPDATE))
    assert workbook.sheet["C14"] == 1450 and workbook.writes == 1  # it ran without waiting for approval
    assert workbook.sessions == ["open", "closed"]  # one session, closed
    assert message["content"]["items"][0]["summary"] == "Clients.xlsx · Sheet1!C14: 1,200 → 1,450"
    (stored,) = await _rows(application)
    assert stored.before["formulas"] == [[1200]] and stored.before["address"] == "C14" and stored.reversible
    done = await client.post(f"/staff/changes/{message['id']}/reject", headers=headers)
    assert done.status_code == 200 and done.json()["content"]["items"][0]["outcome"] == "reverted"
    assert workbook.sheet["C14"] == 1200 and workbook.sessions == ["open", "closed", "open", "closed"]
    assert [row.status for row in await _rows(application)] == ["reverted"]


@pytest.mark.asyncio
async def test_only_the_cells_the_write_changed_are_put_back(api, workbook):
    client, application = api
    headers = await _staff(application)
    both = ("excel_update_range", {"file_id": FILE, "sheet": "Sheet1", "address": "B2:B3", "values": [["Acme"], [7]]})
    message = _changes(await _turn(client, application, headers, both))
    assert message["content"]["items"][0]["summary"] == "Clients.xlsx · Sheet1!B2:B3: B3 5 → 7"
    workbook.sheet["B2"] = "Renamed by someone"  # a cell this write did not change
    await client.post(f"/staff/changes/{message['id']}/reject", headers=headers)
    assert workbook.sheet["B3"] == 5 and workbook.sheet["B2"] == "Renamed by someone"


@pytest.mark.asyncio
async def test_a_cell_changed_since_is_a_conflict_and_is_not_overwritten(api, workbook):
    client, application = api
    headers = await _staff(application)
    message = _changes(await _turn(client, application, headers, UPDATE))
    workbook.sheet["C14"] = 9999  # someone else edited it
    done = await client.post(f"/staff/changes/{message['id']}/reject", headers=headers)
    item = done.json()["content"]["items"][0]
    assert item["outcome"] == "conflict" and "C14" in item["note"]
    assert workbook.sheet["C14"] == 9999
    assert [row.status for row in await _rows(application)] == ["revert_conflict"]


@pytest.mark.asyncio
async def test_a_table_row_update_reads_the_row_first_and_reject_restores_only_its_columns(api, workbook):
    client, application = api
    headers = await _staff(application)
    message = _changes(await _turn(client, application, headers, ROW))
    assert workbook.rows[0] == ["Acme", 1450, "Late"]
    assert message["content"]["items"][0]["summary"] == "Clients.xlsx · Clients row 0: Amount 1,200 → 1,450, Status Open → Late"
    (stored,) = await _rows(application)
    assert stored.before["row"] == ["Acme", 1200, "Open"] and stored.before["columns"] == ["Amount", "Status"]
    workbook.rows[0][0] = "Acme Ltd"  # another column, edited meanwhile
    done = await client.post(f"/staff/changes/{message['id']}/reject", headers=headers)
    assert done.json()["content"]["items"][0]["outcome"] == "reverted"
    assert workbook.rows[0] == ["Acme Ltd", 1200, "Open"]


@pytest.mark.asyncio
async def test_an_added_row_is_undone_by_deleting_it_unless_it_changed(api, workbook):
    client, application = api
    headers = await _staff(application)
    message = _changes(await _turn(client, application, headers, ADD))
    assert workbook.rows[-1] == ["Gamma", 90, ""] and len(workbook.rows) == 3
    assert message["content"]["items"][0]["summary"] == "Clients.xlsx · Clients: row added (Gamma, 90, empty)"
    done = await client.post(f"/staff/changes/{message['id']}/reject", headers=headers)
    assert done.json()["content"]["items"][0]["outcome"] == "reverted" and len(workbook.rows) == 2
    assert ("DELETE", "/tables/Clients/rows/itemAt(index=2)") in workbook.log
    # A row that was edited after it was added is not deleted.
    second = _changes(await _turn(client, application, headers, ADD))
    workbook.rows[-1][1] = 91
    again = await client.post(f"/staff/changes/{second['id']}/reject", headers=headers)
    assert again.json()["content"]["items"][0]["outcome"] == "conflict" and len(workbook.rows) == 3


@pytest.mark.asyncio
async def test_a_locked_workbook_stops_before_any_write_and_says_so(api, workbook):
    client, application = api
    headers = await _staff(application)
    workbook.locked = True
    thread = await _turn(client, application, headers, UPDATE)
    assert workbook.writes == 0 and workbook.sheet["C14"] == 1200 and workbook.sessions == []
    assert not [row for row in thread["messages"] if row["type"] == "changes"] and not await _rows(application)
    tool_result = next(row for row in thread["messages"] if row["type"] == "function_response")
    assert "open in Excel by someone else" in str(tool_result["content"]) and "Nothing was changed" in str(tool_result["content"])


@pytest.mark.asyncio
async def test_a_rejected_revert_on_a_locked_workbook_changes_nothing(api, workbook):
    client, application = api
    headers = await _staff(application)
    message = _changes(await _turn(client, application, headers, UPDATE))
    workbook.locked = True
    done = await client.post(f"/staff/changes/{message['id']}/reject", headers=headers)
    item = done.json()["content"]["items"][0]
    assert item["outcome"] == "failed" and "locked" in item["note"] and workbook.sheet["C14"] == 1450
    assert "decision" not in done.json()["content"]  # the buttons stay to try again
    workbook.locked = False
    again = await client.post(f"/staff/changes/{message['id']}/reject", headers=headers)
    assert again.json()["content"]["items"][0]["outcome"] == "reverted" and workbook.sheet["C14"] == 1200


@pytest.mark.asyncio
async def test_policy_rules_and_bulk_writes_still_wait_for_approval(api, workbook):
    client, application = api
    headers = await _staff(application, {"rules": [{"match": {"tool": "excel_add_table_row"}, "decision": "approve"}]})
    thread = await _turn(client, application, headers, ADD)
    assert len(workbook.rows) == 2 and workbook.writes == 0
    assert "pending_approval" in str([row["content"] for row in thread["messages"]])
    big = ("excel_update_range", {"file_id": FILE, "sheet": "Sheet1", "address": "A1:A12", "values": [[n] for n in range(12)]})
    thread = await _turn(client, application, headers, big)
    assert workbook.writes == 0 and "pending_approval" in str([row["content"] for row in thread["messages"]])


@pytest.mark.asyncio
async def test_what_cannot_run_is_refused_without_an_approval(api, workbook, monkeypatch):
    client, application = api
    headers = await _staff(application, {"rules": [{"match": {"tool": "excel_update_range"}, "decision": "approve"}]})

    async def refused(file_id: str) -> str:
        call = ("excel_update_range", {"file_id": file_id, "sheet": "Sheet1", "address": "C14", "values": [[1]]})
        thread = await _turn(client, application, headers, call)
        text = str([row["content"] for row in thread["messages"]])
        assert "pending_approval" not in text and workbook.writes == 0
        return text

    assert "Only .xlsx" in await refused("b!me:01SHEET")
    workbook.locked = True
    assert "open in Excel by someone else" in await refused(FILE)
    workbook.locked = False
    plain = workbook.metadata
    monkeypatch.setattr(workbook, "metadata", lambda self, d, i: {**plain(self, d, i), "publication": {"level": "checkout"}})
    assert "locked" in await refused(FILE)


def test_the_default_decision_is_auto_for_staff_only():
    company = type("Company", (), {"write_policy": None, "company_api_write_paths": []})()
    args = {"file_id": FILE, "sheet": "Sheet1", "address": "C14", "values": [[1]]}
    assert decide_write(company, "excel_update_range", args, "staff") == "auto"
    assert decide_write(company, "excel_update_range", args, "automation") == "approve"
    assert decide_write(company, "excel_update_range", args, "visitor") == "approve"
    assert decide_write(company, "excel_update_range", {**args, "needs_confirmation": True}, "staff") == "approve"
    assert decide_write(company, "excel_update_range", args, "staff") == "auto"
    assert not any(name for name in TOOLS if "delete" in name)  # no tool deletes a sheet, a table or a file


@pytest.mark.asyncio
async def test_reads_and_input_checks(api, workbook):
    client, application = api
    headers = await _staff(application)
    thread = await _turn(
        client, application, headers,
        ("excel_list_worksheets", {"file_id": FILE}),
        ("excel_list_tables", {"file_id": FILE}),
        ("excel_read_range", {"file_id": FILE, "sheet": "Sheet1", "address": "B3:D3"}),
        ("excel_read_table", {"file_id": FILE, "table": "Clients"}),
        ("excel_update_range", {"file_id": FILE, "sheet": "Sheet1", "address": "A1:B1", "values": [[1]]}),
        ("excel_update_table_row", {"file_id": FILE, "table": "Clients", "index": 0, "values": {"Nope": 1}}),
    )
    other = await _turn(client, application, headers, ("excel_update_range", {"file_id": "b!me:01SHEET", "sheet": "Sheet1", "address": "A1", "values": [[1]]}))
    assert "Only .xlsx" in str([row["content"] for row in other["messages"] if row["type"] == "function_response"])
    text = str([row["content"] for row in thread["messages"] if row["type"] == "function_response"])
    assert "Sheet1" in text and "'Clients'" in text and "=B3*2" in text and "'Gamma'" not in text
    for wanted in ("values must be 1 rows of 2 cells", "No such column: Nope"):
        assert wanted in text, text[-900:]
    assert workbook.writes == 0 and not await _rows(application)


@pytest.mark.asyncio
async def test_a_failed_change_record_blocks_a_revertible_write_and_says_so(api, workbook, monkeypatch):
    client, application = api
    headers = await _staff(application)

    def broken(*_args, **_kwargs):
        raise RuntimeError("database refused the record")

    monkeypatch.setattr("app.core.changes.ChangeRecord", broken)
    thread = await _turn(client, application, headers, UPDATE)
    assert workbook.writes == 0 and workbook.sheet["C14"] == 1200 and workbook.sessions == []  # the write never ran
    result = next(row for row in thread["messages"] if row["type"] == "function_response")
    assert "could not be recorded" in str(result["content"]) and "nothing was changed" in str(result["content"]).lower()
    assert any(row["type"] == "notice" and "not made" in row["content"]["text"] for row in thread["messages"])
