"""Excel workbook tools: read sheets, ranges and tables, and change cells and table rows.

The file is the id the OneDrive tools give (drive_id:item_id). Nothing here deletes a sheet, a table or a file.
Writes are recorded and can be rejected afterwards: see app/core/excel_changes.py.
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.connectors.microsoft_excel import MAX_ROWS, ExcelClient, ExcelLocked, ExcelRefused
from app.connectors.microsoft_graph import GraphNotConfigured
from app.core.excel_changes import index_arg, range_args, row_changes
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext

FILE = {"type": "string", "description": "The workbook's item_id from the OneDrive tools, such as b!abc:01XYZ. Only .xlsx files."}
NOT_CONFIGURED = {"error": "OneDrive is not configured"}


def register(registry: Registry) -> None:
    for name, description, properties, required, implementation, writes in (
        (
            "excel_list_worksheets",
            "List the worksheets of an Excel workbook in OneDrive or SharePoint.",
            {"file_id": FILE},
            ["file_id"],
            excel_list_worksheets,
            False,
        ),
        (
            "excel_list_tables",
            "List the tables of an Excel workbook, with the sheet each is on.",
            {"file_id": FILE},
            ["file_id"],
            excel_list_tables,
            False,
        ),
        (
            "excel_read_range",
            "Read cells such as A1:D20 from a worksheet: the values, and the formulas where a cell has one.",
            {"file_id": FILE, "sheet": {"type": "string", "description": "Worksheet name."}, "address": {"type": "string", "description": "Cell range, such as C14 or A1:D20."}},
            ["file_id", "sheet", "address"],
            excel_read_range,
            False,
        ),
        (
            "excel_read_table",
            f"Read the rows of an Excel table, with the column names and each row's index (counted from 0). At most {MAX_ROWS} rows.",
            {"file_id": FILE, "table": {"type": "string", "description": "Table name."}, "limit": {"type": "integer", "description": "Rows to read."}, "offset": {"type": "integer", "description": "Rows to skip."}},
            ["file_id", "table"],
            excel_read_table,
            False,
        ),
        (
            "excel_update_range",
            "Change cells in a worksheet. Give values as rows of cells that fit the address exactly. The old values are kept so the change can be rejected. This changes the file. Depending on the company's write rules it runs now, waits for approval, or is refused.",
            {
                "file_id": FILE,
                "sheet": {"type": "string", "description": "Worksheet name."},
                "address": {"type": "string", "description": "Cell range, such as C14 or A1:B2."},
                "values": {"type": "array", "items": {"type": "array", "items": {}}, "description": "Rows of cells: text, numbers, true/false, or a formula starting with =."},
            },
            ["file_id", "sheet", "address", "values"],
            excel_update_range,
            True,
        ),
        (
            "excel_update_table_row",
            "Change cells of one table row. Name only the columns to change. The old values are kept so the change can be rejected. This changes the file. Depending on the company's write rules it runs now, waits for approval, or is refused.",
            {
                "file_id": FILE,
                "table": {"type": "string", "description": "Table name."},
                "index": {"type": "integer", "description": "The row's index from excel_read_table, counted from 0."},
                "values": {"type": "object", "description": "Column name to new value."},
            },
            ["file_id", "table", "index", "values"],
            excel_update_table_row,
            True,
        ),
        (
            "excel_add_table_row",
            "Add a row at the end of a table. Name the columns to fill. It can be rejected, which deletes the row. This changes the file. Depending on the company's write rules it runs now, waits for approval, or is refused.",
            {
                "file_id": FILE,
                "table": {"type": "string", "description": "Table name."},
                "values": {"type": "object", "description": "Column name to value."},
            },
            ["file_id", "table", "values"],
            excel_add_table_row,
            True,
        ),
    ):
        registry.register(ToolSpec(
            name=name,
            description=description,
            parameters={"type": "object", "properties": properties, "required": required},
            implementation=implementation,
            side_effect=writes,
            timeout=90 if writes else None,
        ))


async def _run(ctx: ToolContext, work, *args: Any) -> dict:
    client = ExcelClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        return await asyncio.to_thread(work, client, ctx.settings.microsoft_folders, *args)
    except (ExcelRefused, ExcelLocked) as exc:
        return {"error": str(exc)}
    except GraphNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"Excel failed: {exc}"}


async def excel_list_worksheets(ctx: ToolContext, file_id: str) -> dict:
    def work(client, limits, file_id):
        drive, item, name = client.open_file(file_id, limits)
        return {"name": name, "worksheets": client.worksheets(drive, item)}

    return await _run(ctx, work, file_id)


async def excel_list_tables(ctx: ToolContext, file_id: str) -> dict:
    def work(client, limits, file_id):
        drive, item, name = client.open_file(file_id, limits)
        return {"name": name, "tables": client.tables(drive, item)}

    return await _run(ctx, work, file_id)


async def excel_read_range(ctx: ToolContext, file_id: str, sheet: str, address: str) -> dict:
    def work(client, limits, file_id, sheet, address):
        from app.connectors.microsoft_excel import parse_address

        named, c1, r1, c2, r2 = parse_address(address)
        if (c2 - c1 + 1) * (r2 - r1 + 1) > 5000:
            raise ExcelRefused("Read at most 5000 cells at a time.")
        drive, item, name = client.open_file(file_id, limits)
        got = client.read_range(drive, item, sheet or named, address.rpartition("!")[2].replace("$", ""))
        formulas = [
            [cell if str(cell).startswith("=") else None for cell in row] for row in got["formulas"] or []
        ]
        result = {"name": name, "sheet": sheet or named, "address": got["address"], "values": got["values"]}
        if any(cell for row in formulas for cell in row):
            result["formulas"] = formulas
        return result

    return await _run(ctx, work, file_id, sheet, address)


async def excel_read_table(ctx: ToolContext, file_id: str, table: str, limit: int | None = None, offset: int | None = None) -> dict:
    def work(client, limits, file_id, table, limit, offset):
        drive, item, name = client.open_file(file_id, limits)
        wanted = max(1, min(int(limit or 50), MAX_ROWS))
        columns = client.columns(drive, item, table)
        rows = client.table_rows(drive, item, table, wanted, max(0, int(offset or 0)))
        return {"name": name, "table": table, "columns": columns, "rows": rows}

    return await _run(ctx, work, file_id, table, limit, offset)


async def excel_update_range(ctx: ToolContext, file_id: str, sheet: str, address: str, values: list) -> dict:
    def work(client, limits, args):
        sheet_name, cells_at, cells = range_args(args)
        drive, item, name = client.open_file(args["file_id"], limits)
        with client.session(drive, item) as sid:
            after = client.write_range(drive, item, sheet_name, cells_at, cells, sid)
        return {"status": "updated", "file": args["file_id"], "name": name, "sheet": sheet_name,
                "address": cells_at, "values": after["values"], "formulas": after["formulas"]}

    return await _run(ctx, work, {"file_id": file_id, "sheet": sheet, "address": address, "values": values})


async def excel_update_table_row(ctx: ToolContext, file_id: str, table: str, index: int, values: dict) -> dict:
    def work(client, limits, args):
        drive, item, name = client.open_file(args["file_id"], limits)
        with client.session(drive, item) as sid:
            columns = client.columns(drive, item, args["table"], sid)
            changes = row_changes(columns, args["values"], whole=False)
            position = index_arg(args)
            row = client.table_row(drive, item, args["table"], position, sid)
            row = [*row, *[""] * (len(columns) - len(row))]
            for column, value in changes.items():
                row[column] = value
            after = client.write_table_row(drive, item, args["table"], position, row, sid)
        return {"status": "updated", "file": args["file_id"], "name": name, "table": args["table"], "index": position,
                "columns": [columns[i] for i in sorted(changes)], "values": after}

    return await _run(ctx, work, {"file_id": file_id, "table": table, "index": index, "values": values})


async def excel_add_table_row(ctx: ToolContext, file_id: str, table: str, values: dict) -> dict:
    def work(client, limits, args):
        drive, item, name = client.open_file(args["file_id"], limits)
        with client.session(drive, item) as sid:
            columns = client.columns(drive, item, args["table"], sid)
            changes = row_changes(columns, args["values"], whole=True)
            row = ["" for _ in columns]
            for column, value in changes.items():
                row[column] = value
            index, stored = client.add_table_row(drive, item, args["table"], row, sid)
        return {"status": "added", "file": args["file_id"], "name": name, "table": args["table"], "index": index, "values": stored}

    return await _run(ctx, work, {"file_id": file_id, "table": table, "values": values})
