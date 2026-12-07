"""What the OneDrive and SharePoint sync lists, and what it remembers between runs.

Without folder limits the sync follows Graph delta for the user's OneDrive and every SharePoint library the
user can open, keeps the files it has heard of in the sync state, and syncs the newest LIMIT of them, plus
files shared with the user. With folder limits it lists the direct files of each named folder, like Drive.
A file whose eTag matches the one last synced successfully is listed but not opened again.
"""

from __future__ import annotations

import json
from typing import Any

from app.config import Settings
from app.connectors.microsoft_drive import MicrosoftDriveClient, join_id, split_id

LIMIT = 200  # files synced when there are no limits, and per limited folder
KEPT_FILES = 2000  # files remembered between runs


def load_state(raw: str | None) -> dict:
    try:
        state = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return state if isinstance(state, dict) else {}


def resolve_folders(client: MicrosoftDriveClient, limits: dict[str, str]) -> dict[str, str]:
    """Folder key (drive_id:item_id, with the real id for root) to the name it was given."""
    resolved: dict[str, str] = {}
    own = client.my_drive()["id"]
    for name, value in limits.items():
        drive_id, item_id = split_id(value)
        drive_id = drive_id or own
        if item_id in {"", "root"}:
            item_id = str(client._get(f"/drives/{drive_id}/root", {"$select": "id"}).get("id") or "")
        if item_id:
            resolved[join_id(drive_id, item_id)] = name
    return resolved


def plan(settings: Settings, state: dict | None) -> tuple[list[dict], bool, dict, dict[str, str]]:
    """Files to sync as {meta, folder, key, etag, unchanged}, whether the list was cut short, the new state, and the folder limits."""
    client = MicrosoftDriveClient(settings)
    if not client.configured():
        raise RuntimeError("OneDrive is not configured")
    limits = settings.microsoft_folders
    mode = "selected" if limits else "all"
    signature = json.dumps(sorted(limits.items()))
    state = dict(state or {})
    if state.get("mode") != mode or state.get("signature") != signature:
        state = {"synced": state.get("synced") or {}}  # the listing is rebuilt, what was synced is kept
    state.update(mode=mode, signature=signature)
    synced: dict[str, str] = state.setdefault("synced", {})
    truncated = False
    chosen: dict[str, str] = {}
    current: dict[str, dict] = {}
    if mode == "selected":
        chosen = resolve_folders(client, limits)
        for folder_key, name in chosen.items():
            drive_id, item_id = split_id(folder_key)
            rows, more = client.newest_children(drive_id, item_id, LIMIT)
            truncated = truncated or more
            for row in rows:
                current[join_id(drive_id, row["id"])] = {**_compact(row, drive_id), "folder": name}
    else:
        current, truncated = _all_files(client, state)
    records = []
    for key, row in current.items():
        etag = row.get("etag") or ""
        meta = {
            "id": key,
            "name": row.get("name") or key,
            "mimeType": row.get("mime") or "",
            "size": row.get("size"),
            "modifiedTime": row.get("modified") or "",
            "parents": [join_id(row["drive"], row["parent"])] if row.get("parent") else [],
            "_drive": row["drive"],
            "_item": row["id"],
            "owner": row.get("owner") or "",
        }
        records.append(
            {
                "meta": meta,
                "folder": row.get("folder") or "OneDrive",
                "key": key,
                "etag": etag,
                "unchanged": bool(etag) and synced.get(key) == etag,
            }
        )
    for key in [key for key in synced if key not in current]:
        del synced[key]
    return records, truncated, state, chosen


def _all_files(client: MicrosoftDriveClient, state: dict) -> tuple[dict[str, dict], bool]:
    links: dict[str, str] = state.setdefault("links", {})
    files: dict[str, dict] = state.setdefault("files", {})
    folders: dict[str, str] = state.setdefault("folders", {})
    truncated = False
    own = client.my_drive()
    drives = [own]
    try:
        drives += client.libraries()
    except Exception:
        pass
    names = {drive["id"]: drive["name"] for drive in drives}
    for drive in drives:
        drive_id = drive["id"]
        try:
            items, link, complete = client.delta(drive_id, links.get(drive_id))
        except Exception:
            if drive_id == own["id"]:
                raise
            continue  # a library that refuses is left out
        truncated = truncated or not complete and drive_id not in links
        links[drive_id] = link
        for item in items:
            key = join_id(drive_id, item.get("id") or "")
            if "deleted" in item:
                files.pop(key, None)
            elif "folder" in item:
                folders[key] = item.get("name") or ""
            elif "file" in item:
                files[key] = _compact(item, drive_id)
    for key in [key for key, row in files.items() if row.get("shared")]:
        del files[key]
    for row in client.shared_with_me():
        drive_id = (row.get("parentReference") or {}).get("driveId") or ""
        files[join_id(drive_id, row["id"])] = {**_compact(row, drive_id), "shared": True}
    newest = sorted(files.items(), key=lambda pair: pair[1].get("modified") or "", reverse=True)
    if len(newest) > KEPT_FILES:
        for key, _row in newest[KEPT_FILES:]:
            del files[key]
    truncated = truncated or len(newest) > LIMIT
    current = {}
    for key, row in newest[:LIMIT]:
        parent = join_id(row["drive"], row.get("parent") or "")
        current[key] = {**row, "folder": folders.get(parent) or names.get(row["drive"]) or ("Shared with me" if row.get("shared") else "OneDrive")}
    return current, truncated


def _compact(row: dict[str, Any], drive_id: str) -> dict[str, Any]:
    reference = row.get("parentReference") or {}
    owner = ((row.get("createdBy") or {}).get("user") or {}).get("displayName") or ""
    modified = row.get("lastModifiedDateTime") or ""
    return {
        "id": row.get("id"),
        "drive": drive_id,
        "name": row.get("name") or "",
        "size": row.get("size"),
        "mime": (row.get("file") or {}).get("mimeType") or "",
        "modified": modified,
        "etag": row.get("eTag") or row.get("cTag") or modified,
        "parent": reference.get("id") or "",
        "owner": owner,
    }
