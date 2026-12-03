"""Google Drive tools. Missing configuration returns an error and does not crash startup."""

from __future__ import annotations

import asyncio
from typing import Any

from app.connectors.google_drive import DriveNotConfigured, GoogleDriveClient
from app.core.permissions import allowed_folder_ids, drive_scope_of, folder_allowed
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.tools.documents import (
    extract_csv,
    extract_docx_text,
    extract_pdf_text,
    extract_spreadsheet,
    extract_text_file,
    notebook_text,
)

NOT_CONFIGURED = {"error": "Drive is not configured"}


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="drive_upload_file",
        description="Upload a text file into a Drive folder. This changes Drive. Depending on the company's write rules it runs now, waits for human approval, or is refused.",
        parameters={
            "type": "object",
            "properties": {
                "folder": {"type": "string", "description": "Destination folder key."},
                "name": {"type": "string", "description": "File name."},
                "content": {"type": "string", "description": "File text."},
                "mime_type": {"type": "string", "description": "MIME type. Default text/plain."},
            },
            "required": ["folder", "name", "content"],
        },
        implementation=drive_upload_file,
        side_effect=True,
    ))
    registry.register(ToolSpec(
        name="drive_move_file",
        description="Move a Drive file into another configured folder. Depending on the company's write rules it runs now, waits for human approval, or is refused.",
        parameters={
            "type": "object",
            "properties": {
                "file_id": {"type": "string", "description": "Drive file id."},
                "target_folder": {"type": "string", "description": "Destination folder key."},
            },
            "required": ["file_id", "target_folder"],
        },
        implementation=drive_move_file,
        side_effect=True,
    ))
    registry.register(ToolSpec(
        name="drive_create_draft_document",
        description="Create a Google Doc draft from text. Depending on the company's write rules it runs now, waits for human approval, or is refused.",
        parameters={
            "type": "object",
            "properties": {
                "folder": {"type": "string", "description": "Folder key. Use Drafts unless told otherwise."},
                "title": {"type": "string", "description": "Document title."},
                "content": {"type": "string", "description": "Document body."},
            },
            "required": ["folder", "title", "content"],
        },
        implementation=drive_create_draft_document,
        side_effect=True,
    ))


async def drive_search_files(
    ctx: ToolContext,
    query: str,
    folder: str | None = None,
    mime_type: str | None = None,
    modified_after: str | None = None,
    max_results: int = 10,
) -> dict:
    denied = folder_allowed(ctx, folder)
    if denied:
        return denied
    client = GoogleDriveClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        if folder:
            folder_ids = [client.folder_id(folder)]
        else:
            folder_ids = list(allowed_folder_ids(ctx).values())
            if not folder_ids:
                return {"error": "This agent has no Drive folders."}
        files = await asyncio.to_thread(
            client.search,
            query,
            folder_ids=folder_ids,
            mime_type=mime_type,
            modified_after=modified_after,
            max_results=max_results,
        )
    except DriveNotConfigured as exc:
        return {"error": str(exc)}
    except Exception as exc:
        return {"error": f"Drive search failed: {exc}"}
    return {"files": files}


async def drive_list_folder(ctx: ToolContext, folder: str, max_results: int = 50) -> dict:
    denied = folder_allowed(ctx, folder)
    if denied:
        return denied
    client = GoogleDriveClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        files = await asyncio.to_thread(client.list_folder, client.folder_id(folder), max_results)
    except Exception as exc:
        return {"error": f"Drive list failed: {exc}"}
    return {"folder": folder, "files": files}


async def drive_read_file(ctx: ToolContext, file_id: str, max_chars: int | None = None) -> dict:
    loaded = await load_drive_bytes(ctx, file_id)
    if isinstance(loaded, dict):
        return loaded
    meta, data = loaded
    text, note = await _text_from_file(ctx, meta, data)
    if len(text) > 200_000:
        text = text[:200_000]
        note = (note + " " if note else "") + "Extraction stopped after 200000 characters."
    return {"id": meta.get("id"), "name": meta.get("name"), "mime_type": meta.get("mimeType"), "text": text, "note": note}


async def drive_upload_file(
    ctx: ToolContext,
    folder: str,
    name: str,
    content: str,
    mime_type: str = "text/plain",
) -> dict:
    denied = folder_allowed(ctx, folder)
    if denied:
        return denied
    client = GoogleDriveClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        created = await asyncio.to_thread(
            client.upload,
            folder_id=client.folder_id(folder),
            name=name,
            content=content.encode("utf-8"),
            mime_type=mime_type,
        )
    except Exception as exc:
        return {"error": f"Drive upload failed: {exc}"}
    return {"status": "uploaded", "file": created}


async def drive_move_file(ctx: ToolContext, file_id: str, target_folder: str) -> dict:
    denied = folder_allowed(ctx, target_folder)
    if denied:
        return denied
    client = GoogleDriveClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        moved = await asyncio.to_thread(client.move, file_id, client.folder_id(target_folder))
    except Exception as exc:
        return {"error": f"Drive move failed: {exc}"}
    return {"status": "moved", "file": moved}


async def drive_create_draft_document(ctx: ToolContext, folder: str, title: str, content: str) -> dict:
    denied = folder_allowed(ctx, folder)
    if denied:
        return denied
    client = GoogleDriveClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        created = await asyncio.to_thread(
            client.create_draft_document,
            folder_id=client.folder_id(folder),
            title=title,
            content=content,
        )
    except Exception as exc:
        return {"error": f"Drive draft failed: {exc}"}
    return {"status": "draft_created", "file": created}


async def load_drive_bytes(ctx: ToolContext, file_id: str) -> dict | tuple[dict, bytes]:
    client = GoogleDriveClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        meta = await asyncio.to_thread(client.metadata, file_id)
        if not _parents_allowed(ctx, meta.get("parents") or []):
            return {"error": "This agent cannot read that file."}
        data = await asyncio.to_thread(client.download, file_id, meta.get("mimeType") or "")
    except DriveNotConfigured as exc:
        return {"error": str(exc)}
    except Exception as exc:
        return {"error": f"Drive read failed: {exc}"}
    return meta, data


def _parents_allowed(ctx: ToolContext, parents: list[str]) -> bool:
    """Selected folders stay limited. All folders is an explicit company setting."""
    scope = drive_scope_of(ctx.settings)
    if scope == "all":
        return True
    if scope == "none":
        return False
    allowed = set(allowed_folder_ids(ctx).values())
    if not allowed or not parents:
        return False
    return bool(set(parents) & allowed)


async def _text_from_file(ctx: ToolContext, meta: dict, data: bytes) -> tuple[str, str]:
    mime = meta.get("mimeType") or ""
    name = (meta.get("name") or "").lower()
    if mime == "application/vnd.google-apps.document" or mime.startswith("text/"):
        return extract_text_file(data), ""
    if mime == "application/vnd.google-apps.spreadsheet" or name.endswith(".csv") or mime == "text/csv":
        if mime == "application/vnd.google-apps.spreadsheet" or name.endswith(".csv") or mime == "text/csv":
            table = await asyncio.to_thread(extract_csv, data)
            return _table_text(table), ""
    if name.endswith(".xlsx") or mime.endswith("spreadsheetml.sheet"):
        table = await asyncio.to_thread(extract_spreadsheet, data)
        return _table_text(table), ""
    if name.endswith(".docx") or mime.endswith("wordprocessingml.document"):
        return await asyncio.to_thread(extract_docx_text, data), ""
    if name.endswith(".ipynb") or mime in {"application/vnd.google.colaboratory", "application/x-ipynb+json"}:
        text = notebook_text(data)
        if text:
            return text, ""
    if mime == "application/pdf" or name.endswith(".pdf"):
        text = await asyncio.to_thread(extract_pdf_text, data)
        if len(text.strip()) >= 40:
            return text, ""
        visual = await _gemini_read(ctx, data, "application/pdf", "Extract the visible text from this scanned PDF.")
        return visual, "Little embedded text. Read with the model."
    if mime.startswith("image/"):
        visual = await _gemini_read(ctx, data, mime, "Describe and transcribe this image.")
        return visual, "Read from the image."
    try:
        return extract_text_file(data), ""
    except Exception:
        return "", "Could not extract text from this file type."


async def _gemini_read(ctx: ToolContext, data: bytes, mime: str, prompt: str) -> str:
    if not ctx.settings.gemini_api_key:
        return "The file has no extractable text and GEMINI_API_KEY is not configured."
    model = ctx.settings.gemini_file_model
    return await ctx.gemini.understand_file(model=model, prompt=prompt, data=data, mime_type=mime)


def _table_text(table: dict) -> str:
    headers = table.get("headers") or []
    lines = ["\t".join(str(item or "") for item in headers)]
    for row in table.get("rows") or []:
        lines.append("\t".join(str(item or "") for item in row))
    return "\n".join(lines)
