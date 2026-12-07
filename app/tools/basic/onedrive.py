"""OneDrive and SharePoint implementations of the basic tools. Read only."""

from __future__ import annotations

import asyncio

from app.connectors.microsoft_drive import SEARCH_DRIVES, MicrosoftDriveClient, join_id, split_id
from app.connectors.microsoft_graph import GraphNotConfigured
from app.knowledge.onedrive import resolve_folders
from app.tools.basic.common import clamp, public_item
from app.core.types import ToolContext

NOT_CONFIGURED = {"error": "OneDrive is not configured"}
READ_BYTES = 15 * 1024 * 1024
READ_CHARS = 200_000
KINDS = {"pdf": "pdf", "docx": "docx", "xlsx": "xlsx", "pptx": "pptx", "csv": "csv", "txt": "txt", "md": "txt"}


class _Refused(Exception):
    pass


def _kind(row: dict) -> str:
    if "folder" in row:
        return "folder"
    name = (row.get("name") or "").lower()
    return KINDS.get(name.rsplit(".", 1)[-1], "") or (row.get("file") or {}).get("mimeType") or ""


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
    return await _query(ctx, query, date_from, date_to, item_type, parent, author, clamp(limit, 10, 50), cursor)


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
    return await _query(ctx, "", date_from, date_to, item_type, parent, author, clamp(limit, 25, 100), cursor)


async def read_item(ctx: ToolContext, item_id: str, max_chars: int | None = None) -> dict:
    client = MicrosoftDriveClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        row, text = await asyncio.to_thread(_read, client, ctx.settings.microsoft_folders, item_id)
    except _Refused as exc:
        return {"error": str(exc)}
    except GraphNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"OneDrive read failed: {exc}"}
    limit = min(max_chars or READ_CHARS, READ_CHARS)
    note = "Extraction stopped after 200000 characters." if len(text) > limit else ""
    if not text.strip() and (row.get("name") or "").lower().endswith(".pdf"):
        note = "This PDF has no embedded text; it may be a scan."
    return {
        "source": "onedrive",
        "item_id": item_id,
        "name": row.get("name"),
        "item_type": _kind(row),
        "text": text[:limit],
        "note": note,
    }


def _read(client: MicrosoftDriveClient, limits: dict, item_id: str) -> tuple[dict, str]:
    drive_id, item = split_id(item_id)
    drive_id = drive_id or client.my_drive()["id"]
    row = client.metadata(drive_id, item)
    if "file" not in row:
        raise _Refused("That item is a folder. List it instead.")
    if limits:
        chosen = resolve_folders(client, limits)
        if join_id(drive_id, (row.get("parentReference") or {}).get("id") or "") not in chosen:
            raise _Refused("That file is outside the OneDrive folder limits.")
    mime = (row.get("file") or {}).get("mimeType") or ""
    if mime.startswith(("image/", "video/", "audio/")):
        raise _Refused("Images, audio and video cannot be read as text.")
    if int(row.get("size") or 0) > READ_BYTES:
        raise _Refused("That file is larger than 15 MB.")
    from app.connectors.file_text import file_text  # imported here: the tools package loads before it

    data = client.download(drive_id, item)
    return row, file_text(row.get("name") or "", mime, data)


async def _query(ctx, words, date_from, date_to, item_type, parent, author, limit, cursor) -> dict:
    client = MicrosoftDriveClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        rows, next_cursor, drive_of = await asyncio.to_thread(
            _find, client, ctx.settings.microsoft_folders, words, parent, limit, cursor
        )
    except _Refused as exc:
        return {"error": str(exc)}
    except GraphNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"OneDrive search failed: {exc}"}
    wanted = (item_type or "").lower()
    items = []
    for row in rows:
        modified = (row.get("lastModifiedDateTime") or "")[:10]
        maker = ((row.get("createdBy") or {}).get("user") or {}).get("displayName") or ""
        if (date_from and modified < date_from) or (date_to and modified > date_to):
            continue
        if wanted and wanted not in {_kind(row).lower(), ((row.get("file") or {}).get("mimeType") or "").lower()}:
            continue
        if author and author.lower() not in maker.lower():
            continue
        drive_id = (row.get("parentReference") or {}).get("driveId") or drive_of
        items.append(
            public_item(
                {
                    "item_id": join_id(drive_id, row.get("id") or ""),
                    "name": row.get("name"),
                    "date": modified,
                    "item_type": _kind(row),
                    "author": maker,
                    "parent": join_id(drive_id, (row.get("parentReference") or {}).get("id") or ""),
                }
            )
        )
    result: dict = {"items": items}
    if next_cursor:
        result["next_cursor"] = next_cursor
    return result


def _find(client: MicrosoftDriveClient, limits: dict, words: str, parent: str | None, limit: int, cursor: str | None):
    own = client.my_drive()["id"]
    chosen = resolve_folders(client, limits) if limits else {}
    needle = (words or "").strip()
    if parent:
        key = _folder_key(parent, limits, chosen, own)
        if limits and key not in chosen:
            raise _Refused("That folder is outside the OneDrive folder limits.")
        drive_id, item = split_id(key)
        rows, following = client.children(drive_id, item, limit, cursor)
        if limits:
            rows = [row for row in rows if "file" in row]
        if needle:
            rows = [row for row in rows if needle.lower() in (row.get("name") or "").lower()]
        return rows, following, drive_id
    if needle:
        drives = [client.my_drive(), *client.libraries()][:SEARCH_DRIVES]
        rows: list[dict] = []
        for drive in drives:
            try:
                found = client.search(drive["id"], needle, limit)
            except Exception:
                continue
            for row in found:
                reference = row.get("parentReference") or {}
                row.setdefault("parentReference", {})["driveId"] = reference.get("driveId") or drive["id"]
                if not limits or join_id(row["parentReference"]["driveId"], reference.get("id") or "") in chosen:
                    rows.append(row)
        rows.sort(key=lambda row: row.get("lastModifiedDateTime") or "", reverse=True)
        return rows[:limit], None, own
    if limits:
        rows = []
        for key in chosen:
            drive_id, item = split_id(key)
            found, _more = client.newest_children(drive_id, item, limit)
            for row in found:
                row.setdefault("parentReference", {})["driveId"] = drive_id
            rows.extend(found)
        rows.sort(key=lambda row: row.get("lastModifiedDateTime") or "", reverse=True)
        return rows[:limit], None, own
    rows, following = client.children(own, "root", limit, cursor)
    return rows, following, own


def _folder_key(parent: str, limits: dict, chosen: dict, own: str) -> str:
    """A folder name from the company's limits, root, or a drive_id:item_id."""
    name = parent.strip()
    for label, value in limits.items():
        if label.lower() == name.lower():
            return next((key for key, given in chosen.items() if given == label), name)
    if name.lower() in {"root", "onedrive", "/"}:
        return join_id(own, "root")
    drive_id, item = split_id(name)
    return join_id(drive_id or own, item)
