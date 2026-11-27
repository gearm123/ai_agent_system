"""Document tools exposed to agents. They read a Drive file id, or bytes for internal callers."""

from __future__ import annotations

import asyncio

from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.tools.documents import (
    extract_csv,
    extract_docx_text,
    extract_pdf_tables,
    extract_pdf_text,
    extract_spreadsheet,
    extract_text_file,
)
from app.tools.drive import load_drive_bytes


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="extract_pdf_tables",
        description="Extract tables from a PDF stored in Drive. Returns rows. Use this when the user asks about a table inside a PDF.",
        parameters={
            "type": "object",
            "properties": {"file_id": {"type": "string", "description": "Drive file id of the PDF."}},
            "required": ["file_id"],
        },
        implementation=extract_pdf_tables_tool,
    ))
    registry.register(ToolSpec(
        name="extract_pdf_text",
        description="Extract embedded text from a PDF in Drive. Empty text usually means a scan.",
        parameters={
            "type": "object",
            "properties": {"file_id": {"type": "string", "description": "Drive file id of the PDF."}},
            "required": ["file_id"],
        },
        implementation=extract_pdf_text_tool,
    ))
    registry.register(ToolSpec(
        name="extract_docx_text",
        description="Extract text from a DOCX file in Drive.",
        parameters={
            "type": "object",
            "properties": {"file_id": {"type": "string", "description": "Drive file id."}},
            "required": ["file_id"],
        },
        implementation=extract_docx_tool,
    ))
    registry.register(ToolSpec(
        name="extract_spreadsheet",
        description="Read an XLSX file from Drive as headers and rows.",
        parameters={
            "type": "object",
            "properties": {
                "file_id": {"type": "string", "description": "Drive file id."},
                "sheet": {"type": "string", "description": "Optional sheet name."},
                "max_rows": {"type": "integer", "description": "Maximum data rows. Default 200."},
            },
            "required": ["file_id"],
        },
        implementation=extract_spreadsheet_tool,
    ))
    registry.register(ToolSpec(
        name="extract_csv",
        description="Read a CSV file from Drive as headers and rows.",
        parameters={
            "type": "object",
            "properties": {
                "file_id": {"type": "string", "description": "Drive file id."},
                "max_rows": {"type": "integer", "description": "Maximum rows. Default 200."},
            },
            "required": ["file_id"],
        },
        implementation=extract_csv_tool,
    ))
    registry.register(ToolSpec(
        name="extract_text_file",
        description="Read a plain text file from Drive.",
        parameters={
            "type": "object",
            "properties": {"file_id": {"type": "string", "description": "Drive file id."}},
            "required": ["file_id"],
        },
        implementation=extract_text_tool,
    ))


async def extract_pdf_tables_tool(ctx: ToolContext, file_id: str) -> dict:
    data = await _bytes(ctx, file_id)
    if isinstance(data, dict):
        return data
    return await asyncio.to_thread(extract_pdf_tables, data)


async def extract_pdf_text_tool(ctx: ToolContext, file_id: str) -> dict:
    data = await _bytes(ctx, file_id)
    if isinstance(data, dict):
        return data
    text = await asyncio.to_thread(extract_pdf_text, data)
    return {"text": text}


async def extract_docx_tool(ctx: ToolContext, file_id: str) -> dict:
    data = await _bytes(ctx, file_id)
    if isinstance(data, dict):
        return data
    return {"text": await asyncio.to_thread(extract_docx_text, data)}


async def extract_spreadsheet_tool(
    ctx: ToolContext,
    file_id: str,
    sheet: str | None = None,
    max_rows: int = 200,
) -> dict:
    data = await _bytes(ctx, file_id)
    if isinstance(data, dict):
        return data
    return await asyncio.to_thread(extract_spreadsheet, data, sheet, max_rows)


async def extract_csv_tool(ctx: ToolContext, file_id: str, max_rows: int = 200) -> dict:
    data = await _bytes(ctx, file_id)
    if isinstance(data, dict):
        return data
    return await asyncio.to_thread(extract_csv, data, max_rows)


async def extract_text_tool(ctx: ToolContext, file_id: str) -> dict:
    data = await _bytes(ctx, file_id)
    if isinstance(data, dict):
        return data
    return {"text": extract_text_file(data)}


async def _bytes(ctx: ToolContext, file_id: str) -> dict | bytes:
    loaded = await load_drive_bytes(ctx, file_id)
    if isinstance(loaded, dict):
        return loaded
    return loaded[1]
