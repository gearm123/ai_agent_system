"""Excel workbooks in OneDrive and SharePoint through the Graph workbook API. Calls are synchronous.

Every write runs inside a workbook session that persists its changes and is closed afterwards. A workbook that
someone is editing in Excel refuses the session, so a locked file stops the operation before anything is written.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from typing import Any, Iterator
from urllib.parse import quote

import httpx

from app.connectors.microsoft_drive import MicrosoftDriveClient, join_id, split_id
from app.connectors.microsoft_graph import GRAPH, GraphNotConfigured

MAX_CELLS = 500
MAX_ROWS = 200
LOCKED = (
    "The workbook is open in Excel by someone else, so it is locked. Nothing was changed. "
    "Ask them to close it, or try again in a moment."
)


class ExcelLocked(RuntimeError):
    pass


class ExcelRefused(RuntimeError):
    """The file or the request is not one these tools may touch. The message is meant for the model."""


def column_number(letters: str) -> int:
    number = 0
    for letter in letters.upper():
        number = number * 26 + ord(letter) - 64
    return number


def column_letters(number: int) -> str:
    letters = ""
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def parse_address(address: str) -> tuple[str, int, int, int, int]:
    """A1 or A1:D20, with an optional Sheet! in front: sheet, first column, first row, last column, last row."""
    sheet, _bang, cells = address.replace("$", "").rpartition("!")
    found = re.fullmatch(r"([A-Za-z]{1,3})([0-9]{1,7})(?::([A-Za-z]{1,3})([0-9]{1,7}))?", cells.strip())
    if not found:
        raise ExcelRefused(f"'{address}' is not a cell range such as C14 or A1:D20.")
    c1, r1 = column_number(found.group(1)), int(found.group(2))
    c2, r2 = (column_number(found.group(3)), int(found.group(4))) if found.group(3) else (c1, r1)
    if c2 < c1 or r2 < r1 or r1 < 1:
        raise ExcelRefused(f"'{address}' is not a valid range.")
    return sheet.strip("'"), c1, r1, c2, r2


def cell_names(address: str) -> list[list[str]]:
    """The cell names of a range, by row."""
    _sheet, c1, r1, c2, r2 = parse_address(address)
    return [[f"{column_letters(column)}{row}" for column in range(c1, c2 + 1)] for row in range(r1, r2 + 1)]


class ExcelClient(MicrosoftDriveClient):
    def _send(
        self, method: str, path: str, body: dict | None = None, session_id: str | None = None, params: dict | None = None
    ) -> dict[str, Any]:
        if not self.configured():
            raise GraphNotConfigured("Microsoft 365 is not configured.")
        headers = {"Authorization": "Bearer " + self._access_token()}
        if session_id:
            headers["workbook-session-id"] = session_id
        response = httpx.request(method, GRAPH + path, json=body, params=params, headers=headers, timeout=60)
        if response.status_code >= 400:
            try:
                error = (response.json().get("error") or {}) if response.content else {}
            except ValueError:
                error = {}
            if response.status_code == 423 or "locked" in str(error.get("code") or "").lower():
                raise ExcelLocked(LOCKED)
            raise RuntimeError(f"Microsoft Graph returned {response.status_code}: {str(error.get('message') or '')[:200]}")
        return response.json() if response.content else {}

    # A file is named drive_id:item_id, as the OneDrive tools give it.

    def open_file(self, file_id: str, limits: dict[str, str]) -> tuple[str, str, str]:
        """drive id, item id and name of an .xlsx file this company allows, or ExcelRefused."""
        from app.knowledge.onedrive import resolve_folders

        drive_id, item = split_id(file_id)
        drive_id = drive_id or self.my_drive()["id"]
        row = self.metadata(drive_id, item)
        name = row.get("name") or item
        if "file" not in row:
            raise ExcelRefused("That is a folder, not a workbook.")
        if not name.lower().endswith((".xlsx", ".xlsm")):
            raise ExcelRefused("Only .xlsx workbooks can be edited.")
        if limits and join_id(drive_id, (row.get("parentReference") or {}).get("id") or "") not in resolve_folders(self, limits):
            raise ExcelRefused("That workbook is outside the OneDrive folder limits.")
        return drive_id, item, name

    @contextmanager
    def session(self, drive_id: str, item: str) -> Iterator[str]:
        """A session that keeps its changes. A locked workbook raises ExcelLocked here, before any write."""
        base = f"/drives/{drive_id}/items/{quote(item)}/workbook"
        sid = str(self._send("POST", base + "/createSession", {"persistChanges": True}).get("id") or "")
        try:
            yield sid
        finally:
            try:
                self._send("POST", base + "/closeSession", None, sid)
            except Exception:
                pass  # the session expires by itself; the work is already saved

    def _book(self, drive_id: str, item: str) -> str:
        return f"/drives/{drive_id}/items/{quote(item)}/workbook"

    def worksheets(self, drive_id: str, item: str) -> list[dict]:
        rows = self._send("GET", self._book(drive_id, item) + "/worksheets").get("value") or []
        return [{"name": row.get("name"), "position": row.get("position"), "visibility": row.get("visibility")} for row in rows]

    def tables(self, drive_id: str, item: str) -> list[dict]:
        rows = self._send("GET", self._book(drive_id, item) + "/tables", params={"$expand": "worksheet($select=name)"}).get("value") or []
        return [
            {"name": row.get("name"), "sheet": (row.get("worksheet") or {}).get("name"), "show_headers": row.get("showHeaders")}
            for row in rows
        ]

    def read_range(self, drive_id: str, item: str, sheet: str, address: str, sid: str | None = None) -> dict:
        path = f"{self._book(drive_id, item)}/worksheets/{quote(sheet)}/range(address='{address}')"
        row = self._send("GET", path, session_id=sid, params={"$select": "address,values,formulas,rowCount,columnCount"})
        return {"address": row.get("address"), "values": row.get("values"), "formulas": row.get("formulas")}

    def write_range(self, drive_id: str, item: str, sheet: str, address: str, formulas: list[list], sid: str) -> dict:
        path = f"{self._book(drive_id, item)}/worksheets/{quote(sheet)}/range(address='{address}')"
        self._send("PATCH", path, {"formulas": formulas}, session_id=sid)
        return self.read_range(drive_id, item, sheet, address, sid)

    def columns(self, drive_id: str, item: str, table: str, sid: str | None = None) -> list[str]:
        path = f"{self._book(drive_id, item)}/tables/{quote(table)}/columns"
        rows = self._send("GET", path, session_id=sid, params={"$select": "name,index"}).get("value") or []
        return [str(row.get("name")) for row in sorted(rows, key=lambda row: row.get("index") or 0)]

    def table_rows(self, drive_id: str, item: str, table: str, top: int, skip: int) -> list[dict]:
        path = f"{self._book(drive_id, item)}/tables/{quote(table)}/rows"
        rows = self._send("GET", path, params={"$top": str(top), "$skip": str(skip)}).get("value") or []
        return [{"index": row.get("index"), "values": (row.get("values") or [[]])[0]} for row in rows]

    def table_row(self, drive_id: str, item: str, table: str, index: int, sid: str | None = None) -> list:
        path = f"{self._book(drive_id, item)}/tables/{quote(table)}/rows/itemAt(index={int(index)})"
        return (self._send("GET", path, session_id=sid).get("values") or [[]])[0]

    def write_table_row(self, drive_id: str, item: str, table: str, index: int, values: list, sid: str) -> list:
        path = f"{self._book(drive_id, item)}/tables/{quote(table)}/rows/itemAt(index={int(index)})"
        self._send("PATCH", path, {"values": [values]}, session_id=sid)
        return self.table_row(drive_id, item, table, index, sid)

    def add_table_row(self, drive_id: str, item: str, table: str, values: list, sid: str) -> tuple[int, list]:
        path = f"{self._book(drive_id, item)}/tables/{quote(table)}/rows/add"
        row = self._send("POST", path, {"index": None, "values": [values]}, session_id=sid)
        return int(row.get("index")), (row.get("values") or [values])[0]

    def delete_table_row(self, drive_id: str, item: str, table: str, index: int, sid: str) -> None:
        path = f"{self._book(drive_id, item)}/tables/{quote(table)}/rows/itemAt(index={int(index)})"
        self._send("DELETE", path, session_id=sid)
