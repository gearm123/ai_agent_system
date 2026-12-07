"""Excel writes in the change log: the before-snapshot, the summary line, and the undo.

A snapshot holds exactly the cells or the row a write is about to change. Rejecting a change writes those back
only when the cells still hold what the write put there; otherwise it is a conflict and nothing is overwritten.
A row that was added is undone by deleting that row.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.connectors.microsoft_excel import (
    LOCKED,
    MAX_CELLS,
    ExcelClient,
    ExcelLocked,
    ExcelRefused,
    cell_names,
    parse_address,
)
from app.core.changes import ChangePlan
from app.core.write_paths import EXCEL_WRITE_TOOLS  # noqa: F401

logger = logging.getLogger(__name__)

RESTORE = "EXCEL_RESTORE"
DELETE_ROW = "EXCEL_DELETE_ROW"
_SCALARS = (str, int, float, bool, type(None))


# --- arguments -------------------------------------------------------------------------------------------


def range_args(args: dict[str, Any]) -> tuple[str, str, list[list]]:
    """Sheet, address and the cells to write, checked against each other."""
    sheet = str(args.get("sheet") or "").strip()
    named, c1, r1, c2, r2 = parse_address(str(args.get("address") or ""))
    if named and sheet and named.lower() != sheet.lower():
        raise ExcelRefused("The address names a different sheet than the sheet argument.")
    sheet = sheet or named
    if not sheet:
        raise ExcelRefused("Say which sheet.")
    values = args.get("values")
    wide, high = c2 - c1 + 1, r2 - r1 + 1
    if wide * high > MAX_CELLS:
        raise ExcelRefused(f"Change at most {MAX_CELLS} cells at a time.")
    if not isinstance(values, list) or len(values) != high or any(not isinstance(row, list) or len(row) != wide for row in values):
        raise ExcelRefused(f"values must be {high} rows of {wide} cells to fit {args.get('address')}.")
    if any(not isinstance(cell, _SCALARS) for row in values for cell in row):
        raise ExcelRefused("Each cell must be text, a number, true/false or empty.")
    address = str(args.get("address")).rpartition("!")[2].replace("$", "")
    return sheet, address, [["" if cell is None else cell for cell in row] for row in values]


def row_changes(columns: list[str], values: Any, *, whole: bool) -> dict[int, Any]:
    """Column position to new value. An update names columns; an added row may also give a list in column order."""
    if isinstance(values, list):
        if not whole or len(values) > len(columns):
            raise ExcelRefused(f"Give the row as an object of column names. The table has: {', '.join(columns)}.")
        values = dict(zip(columns, values))
    if not isinstance(values, dict) or not values:
        raise ExcelRefused(f"values must name the columns to set. The table has: {', '.join(columns)}.")
    unknown = [name for name in values if name not in columns]
    if unknown:
        raise ExcelRefused(f"No such column: {', '.join(map(str, unknown))}. The table has: {', '.join(columns)}.")
    if any(not isinstance(cell, _SCALARS) for cell in values.values()):
        raise ExcelRefused("Each value must be text, a number, true/false or empty.")
    return {columns.index(name): ("" if cell is None else cell) for name, cell in values.items()}


def index_arg(args: dict[str, Any]) -> int:
    try:
        index = int(args.get("index"))
    except (TypeError, ValueError):
        raise ExcelRefused("index is the row's position in the table, counted from 0.") from None
    if index < 0:
        raise ExcelRefused("index is the row's position in the table, counted from 0.")
    return index


# --- before-snapshot -------------------------------------------------------------------------------------


async def prepare(ctx: Any, tool: str, args: dict[str, Any]) -> ChangePlan:
    """Read the cells or row as they are now. If that cannot be done, the write does not run."""
    client = ExcelClient(ctx.settings)
    try:
        before = await asyncio.wait_for(
            asyncio.to_thread(_snapshot, client, ctx.settings.microsoft_folders, tool, args), timeout=ctx.settings.tool_timeout_seconds
        )
    except (ExcelRefused, ExcelLocked) as exc:
        return ChangePlan(error=str(exc))
    except Exception as exc:
        logger.info("Excel snapshot failed: %s", type(exc).__name__)
        return ChangePlan(error=f"The workbook could not be read first, so nothing was changed. {exc}")
    return ChangePlan(before=before, reversible=True)


async def refusal(ctx: Any, tool: str, args: dict[str, Any]) -> str | None:
    """Whether the write could run now: the same checks and read as the snapshot, then a session that writes nothing."""
    plan = await prepare(ctx, tool, args)
    if plan.error:
        return plan.error
    drive, _, item = plan.before["file"].partition(":")

    def unlocked() -> None:
        with ExcelClient(ctx.settings).session(drive, item):
            pass

    try:
        await asyncio.wait_for(asyncio.to_thread(unlocked), timeout=ctx.settings.tool_timeout_seconds)
    except (ExcelRefused, ExcelLocked) as exc:
        return str(exc)
    except Exception as exc:
        return f"The workbook cannot be opened for editing, so nothing was changed. {exc}"
    return None


def _snapshot(client: ExcelClient, limits: dict, tool: str, args: dict[str, Any]) -> dict:
    drive, item, name = client.open_file(str(args.get("file_id") or ""), limits)
    if (client.metadata(drive, item).get("publication") or {}).get("level") == "checkout":
        raise ExcelLocked(LOCKED)
    base = {"file": f"{drive}:{item}", "name": name}
    if tool == "excel_update_range":
        sheet, address, _cells = range_args(args)
        now = client.read_range(drive, item, sheet, address)
        return {**base, "kind": "range", "sheet": sheet, "address": address, "values": now["values"], "formulas": now["formulas"]}
    table = str(args.get("table") or "").strip()
    columns = client.columns(drive, item, table)
    if tool == "excel_add_table_row":
        row_changes(columns, args.get("values"), whole=True)
        return {**base, "kind": "add", "table": table}
    index = index_arg(args)
    positions = sorted(row_changes(columns, args.get("values"), whole=False))
    return {**base, "kind": "row", "table": table, "index": index, "columns": [columns[i] for i in positions],
            "positions": positions, "row": client.table_row(drive, item, table, index)}


# --- the record ------------------------------------------------------------------------------------------


def target(args: dict[str, Any], response: Any, before: Any) -> str:
    name = (response or {}).get("name") or (before or {}).get("name") or args.get("file_id") or ""
    kind = (before or {}).get("kind")
    if kind == "range":
        return f"{name} · {before['sheet']}!{before['address']}"
    if kind == "row":
        return f"{name} · {before['table']} row {before['index']}"
    return f"{name} · {(before or {}).get('table') or args.get('table') or ''}"


def undo(plan: ChangePlan, response: Any) -> tuple[str | None, str | None]:
    before = plan.before or {}
    if not plan.reversible or not before.get("file"):
        return None, None
    if before.get("kind") == "add":
        if not isinstance(response, dict) or not isinstance(response.get("index"), int):
            return None, None
        return DELETE_ROW, before["file"]
    return RESTORE, before["file"]


# --- words -----------------------------------------------------------------------------------------------


def _show(value: Any) -> str:
    if value in (None, ""):
        return "empty"
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, int):
        text = f"{value:,}"
    elif isinstance(value, float):
        text = f"{value:,.10g}" if abs(value) < 1e15 else str(value)
    else:
        text = " ".join(str(value).split())
    return text if len(text) <= 60 else text[:57] + "..."


def _same(a: Any, b: Any) -> bool:
    if a in (None, "") and b in (None, ""):
        return True
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return float(a) == float(b)
    return str(a) == str(b)


def _range_diff(row: Any) -> list[tuple[str, Any, Any]]:
    """Cell, old value and new value, for the cells this write changed."""
    before = row.before or {}
    after = (row.after or {}).get("formulas") or []
    names = cell_names(before["address"])
    old = before.get("values") or []
    old_formulas = before.get("formulas") or []
    new_values = (row.after or {}).get("values") or []
    found = []
    for r, line in enumerate(names):
        for c, cell in enumerate(line):
            was = old_formulas[r][c] if r < len(old_formulas) and c < len(old_formulas[r]) else ""
            now = after[r][c] if r < len(after) and c < len(after[r]) else ""
            if not _same(was, now):
                shown_old = old[r][c] if r < len(old) and c < len(old[r]) else was
                shown_new = new_values[r][c] if r < len(new_values) and c < len(new_values[r]) else now
                found.append((cell, shown_old if not str(was).startswith("=") else was, shown_new if not str(now).startswith("=") else now))
    return found


def _row_diff(row: Any) -> list[tuple[str, Any, Any]]:
    before = row.before or {}
    new = (row.after or {}).get("values") or []
    old = before.get("row") or []
    return [
        (name, old[p] if p < len(old) else "", new[p] if p < len(new) else "")
        for name, p in zip(before.get("columns") or [], before.get("positions") or [])
        if not _same(old[p] if p < len(old) else "", new[p] if p < len(new) else "")
    ]


def _more(changes: list[str]) -> str:
    extra = f", +{len(changes) - 4} more" if len(changes) > 4 else ""
    return ", ".join(changes[:4]) + extra


def summary(row: Any) -> str:
    before = row.before or {}
    place = row.path
    if before.get("kind") == "add":
        values = (row.after or {}).get("values") or []
        return f"{place}: row added ({_more([_show(item) for item in values])})"
    if before.get("kind") == "range":
        diff = _range_diff(row)
        if not diff:
            return f"{place}: nothing changed"
        if len(diff) == 1 and before["address"].count(":") == 0:
            return f"{place}: {_show(diff[0][1])} → {_show(diff[0][2])}"
        return f"{place}: {_more([f'{cell} {_show(old)} → {_show(new)}' for cell, old, new in diff])}"
    diff = _row_diff(row)
    if not diff:
        return f"{place}: nothing changed"
    return f"{place}: {_more([f'{name} {_show(old)} → {_show(new)}' for name, old, new in diff])}"


def restored_line(row: Any) -> str:
    before = row.before or {}
    if before.get("kind") == "add":
        return f"{row.path} removed (its creation was reverted)"
    diff = _range_diff(row) if before.get("kind") == "range" else _row_diff(row)
    if len(diff) == 1 and before.get("kind") == "range" and before["address"].count(":") == 0:
        return f"{row.path} reverted to {_show(diff[0][1])}"
    if len(diff) == 1:
        return f"{row.path}: {diff[0][0]} reverted to {_show(diff[0][1])}"
    return f"{row.path} reverted"


# --- undo ------------------------------------------------------------------------------------------------


async def revert(settings: Any, row: Any) -> tuple[str, str]:
    """Reverted, conflict or failed, with a note. Nothing is overwritten that changed after the write."""
    client = ExcelClient(settings)
    try:
        return await asyncio.to_thread(_revert, client, settings.microsoft_folders, row)
    except ExcelLocked as exc:
        return "failed", str(exc)
    except ExcelRefused as exc:
        return "failed", str(exc)
    except Exception as exc:
        logger.info("Excel revert failed: %s", type(exc).__name__)
        return "failed", f"The workbook could not be reached. {exc}"[:200]


def _revert(client: ExcelClient, limits: dict, row: Any) -> tuple[str, str]:
    before, after = row.before or {}, row.after or {}
    drive, item, _name = client.open_file(row.revert_path, limits)
    with client.session(drive, item) as sid:
        if row.revert_method == DELETE_ROW:
            index, table = int(after["index"]), before["table"]
            try:
                current = client.table_row(drive, item, table, index, sid)
            except RuntimeError:
                return "conflict", "The row is no longer there."
            if not all(_same(a, b) for a, b in zip(current, after.get("values") or [])) or len(current) != len(after.get("values") or []):
                return "conflict", "The row was changed since."
            client.delete_table_row(drive, item, table, index, sid)
            return "reverted", ""
        if before.get("kind") == "range":
            now = client.read_range(drive, item, before["sheet"], before["address"], sid)["formulas"]
            changed = {cell: (r, c) for r, line in enumerate(cell_names(before["address"])) for c, cell in enumerate(line)}
            wanted = after.get("formulas") or []
            old = before.get("formulas") or []
            restore, differs = [list(line) for line in now], []
            for cell, (r, c) in changed.items():
                if _same(old[r][c], wanted[r][c]):
                    continue  # this write did not change this cell
                if not _same(now[r][c], wanted[r][c]):
                    differs.append(cell)
                restore[r][c] = old[r][c]
            if differs:
                return "conflict", f"Changed again since: {', '.join(differs[:6])}"
            client.write_range(drive, item, before["sheet"], before["address"], restore, sid)
            return "reverted", ""
        table, index, positions = before["table"], int(before["index"]), before["positions"]
        now = client.table_row(drive, item, table, index, sid)
        wanted, old = after.get("values") or [], before.get("row") or []
        differs = [
            before["columns"][i] for i, p in enumerate(positions)
            if not _same(old[p] if p < len(old) else "", wanted[p] if p < len(wanted) else "")
            and not _same(now[p] if p < len(now) else "", wanted[p] if p < len(wanted) else "")
        ]
        if differs:
            return "conflict", f"Changed again since: {', '.join(differs)}"
        restore = list(now)
        for p in positions:
            restore[p] = old[p] if p < len(old) else ""
        client.write_table_row(drive, item, table, index, restore, sid)
        return "reverted", ""
