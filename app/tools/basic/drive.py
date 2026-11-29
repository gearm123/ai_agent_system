"""Drive implementations of the five basic tools."""

from __future__ import annotations

import asyncio
import re

from app.companies import google_refresh
from app.connectors.google_drive import DriveNotConfigured, GoogleDriveClient
from app.core.permissions import allowed_folder_ids, drive_scope_of, folder_allowed
from app.core.types import ToolContext
from app.tools.basic.common import clamp, public_item
from app.tools.drive import drive_read_file

MIME_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv",
    "txt": "text/plain",
    "google_doc": "application/vnd.google-apps.document",
    "google_sheet": "application/vnd.google-apps.spreadsheet",
    "notebook": "application/vnd.google.colaboratory",
}


def _mime(item_type: str | None) -> str | None:
    if not item_type:
        return None
    if "/" in item_type:
        return item_type
    return MIME_TYPES.get(item_type.lower())


def _kind(mime: str | None, name: str) -> str:
    lowered = (name or "").lower()
    if (mime or "") == MIME_TYPES["notebook"] or lowered.endswith(".ipynb"):
        return "notebook"
    for label, value in MIME_TYPES.items():
        if label == "notebook":
            continue
        if mime == value or lowered.endswith("." + label):
            return label
    return mime or ""


async def search_items(
    ctx: ToolContext,
    query: str,
    date_from: str | None = None,
    date_to: str | None = None,
    item_type: str | None = None,
    parent: str | None = None,
    author: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
) -> dict:
    return await _query(
        ctx,
        words=query,
        date_from=date_from,
        date_to=date_to,
        item_type=item_type,
        parent=parent,
        author=author,
        limit=clamp(limit, 10, 50),
        cursor=cursor,
    )


async def list_items(
    ctx: ToolContext,
    date_from: str | None = None,
    date_to: str | None = None,
    item_type: str | None = None,
    parent: str | None = None,
    author: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
) -> dict:
    return await _query(
        ctx,
        words="",
        date_from=date_from,
        date_to=date_to,
        item_type=item_type,
        parent=parent,
        author=author,
        limit=clamp(limit, 25, 100),
        cursor=cursor,
    )


async def read_item(ctx: ToolContext, item_id: str, max_chars: int | None = None) -> dict:
    loaded = await drive_read_file(ctx, item_id, max_chars=max_chars)
    if "error" in loaded:
        return loaded
    return {
        "source": "drive",
        "item_id": loaded.get("id"),
        "name": loaded.get("name"),
        "item_type": _kind(loaded.get("mime_type"), loaded.get("name") or ""),
        "text": loaded.get("text") or "",
        "note": loaded.get("note"),
    }


async def _query(
    ctx: ToolContext,
    *,
    words: str,
    date_from: str | None,
    date_to: str | None,
    item_type: str | None,
    parent: str | None,
    author: str | None,
    limit: int,
    cursor: str | None,
) -> dict:
    denied = folder_allowed(ctx, parent)
    if denied:
        return denied
    scope = drive_scope_of(ctx.settings)
    if scope == "none":
        return {"error": "This company has not chosen Drive folders."}
    client = GoogleDriveClient(ctx.settings)
    if not client.configured():
        return {"error": "Drive is not configured"}
    try:
        if parent and scope == "selected" and ctx.settings.drive_folders:
            folder_ids = [client.folder_id(parent)]
        elif parent and scope == "all":
            folder_id = await asyncio.to_thread(_named_folder_id, client, parent)
            if not folder_id:
                return {"items": []}
            folder_ids = [folder_id]
        elif scope == "selected":
            folder_ids = list(allowed_folder_ids(ctx).values())
        else:
            folder_ids = []
    except DriveNotConfigured as exc:
        return {"error": str(exc)}
    if scope == "selected" and not folder_ids:
        return {"error": "This agent has no Drive folders."}
    if scope == "all" and not folder_ids and not google_refresh():
        return {"error": "Drive is not configured"}
    mime = _mime(item_type)
    clauses = ["trashed = false"]
    if folder_ids:
        clauses.insert(0, "(" + " or ".join(f"'{item}' in parents" for item in folder_ids) + ")")
    text_clause = _text_clause(words)
    if text_clause:
        clauses.append(text_clause)
    if (item_type or "").lower() == "notebook":
        clauses.append("(mimeType = 'application/vnd.google.colaboratory' or name contains '.ipynb')")
    elif mime:
        clauses.append(f"mimeType = '{mime}'")
    if date_from:
        clauses.append(f"modifiedTime > '{date_from}T00:00:00Z'")
    if date_to:
        clauses.append(f"modifiedTime < '{date_to}T23:59:59Z'")
    try:
        files, token = await asyncio.to_thread(client.query_page, " and ".join(clauses), limit, cursor)
    except Exception as exc:
        return {"error": f"Drive search failed: {exc}"}
    items = []
    for item in files:
        owners = item.get("owners") or []
        owner = ""
        if owners:
            owner = owners[0].get("displayName") or owners[0].get("emailAddress") or ""
        if author and author.lower() not in owner.lower() and author.lower() not in " ".join(
            (person.get("emailAddress") or "") + (person.get("displayName") or "") for person in owners
        ).lower():
            continue
        items.append(
            public_item(
                {
                    "item_id": item.get("id"),
                    "name": item.get("name"),
                    "date": (item.get("modifiedTime") or "")[:10],
                    "item_type": _kind(item.get("mimeType"), item.get("name") or ""),
                    "author": owner,
                }
            )
        )
    result: dict = {"items": items}
    if token:
        result["next_cursor"] = token
    return result


def _text_clause(words: str) -> str:
    """One contains-group per term. OR splits terms, including Hebrew, instead of searching for the word OR."""
    parts = [part.strip() for part in re.split(r"\s+OR\s+", words or "", flags=re.IGNORECASE) if part.strip()]
    groups = []
    for part in parts:
        safe = part.replace("\\", "\\\\").replace("'", "\\'")
        groups.append(f"(fullText contains '{safe}' or name contains '{safe}')")
    if not groups:
        return ""
    if len(groups) == 1:
        return groups[0]
    return "(" + " or ".join(groups) + ")"


def _named_folder_id(client: GoogleDriveClient, parent: str) -> str | None:
    """The Drive id for a folder name. My Drive is the root."""
    cleaned = (parent or "").strip().strip("/")
    if not cleaned:
        return None
    if cleaned.lower() in {"my drive", "mydrive", "root"}:
        return "root"
    safe = cleaned.replace("\\", "\\\\").replace("'", "\\'")
    files, _token = client.query_page(
        "mimeType = 'application/vnd.google-apps.folder' and "
        f"name = '{safe}' and trashed = false",
        10,
        None,
    )
    for item in files:
        if (item.get("name") or "").lower() == cleaned.lower():
            return item.get("id")
    return None
