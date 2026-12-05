"""In-memory Drive. Files can be added, changed, and deleted between syncs."""

from __future__ import annotations

import re
from typing import Any


class MemoryDrive:
    files: list[dict[str, Any]] = []
    calls: list[str] = []

    def __init__(self, settings=None) -> None:
        self.settings = settings

    @classmethod
    def reset(cls, files: list[dict[str, Any]] | None = None) -> None:
        cls.files = list(files or [])
        cls.calls = []

    def configured(self) -> bool:
        self.calls.append("configured")
        return True

    def folder_id(self, folder_key: str) -> str:
        self.calls.append("folder_id")
        folders = {}
        if self.settings is not None:
            folders = self.settings.drive_folders
        if folder_key not in folders:
            raise RuntimeError(f"Drive folder '{folder_key}' is not configured.")
        return folders[folder_key]

    def list_folder(self, folder_id: str, max_results: int) -> list[dict[str, Any]]:
        self.calls.append("list_folder")
        rows = [self._meta(item) for item in self.files if item["folder_id"] == folder_id]
        return rows[:max_results]

    def query_page(
        self, query: str, page_size: int, cursor: str | None = None, order_by: str | None = None
    ) -> tuple[list[dict], str | None]:
        self.calls.append("query_page")
        offset = int(cursor or 0)
        matched = [self._meta(item) for item in self.files if _query_matches(item, query)]
        if order_by == "modifiedTime desc":
            matched.sort(key=lambda meta: meta["modifiedTime"], reverse=True)
        window = matched[offset : offset + page_size]
        nxt = str(offset + page_size) if offset + page_size < len(matched) else None
        return window, nxt

    def download(self, file_id: str, mime_type: str) -> bytes:
        self.calls.append("download")
        for item in self.files:
            if item["id"] == file_id:
                return item.get("data") or (item.get("text") or "").encode()
        raise RuntimeError(f"Missing file {file_id}")

    def search(self, query: str, **kwargs) -> list[dict]:
        self.calls.append("search")
        return [self._meta(item) for item in self.files if _query_matches(item, query)]

    @staticmethod
    def _meta(item: dict) -> dict:
        parents = [item["folder_id"]] if item.get("folder_id") else []
        meta = {
            "id": item["id"],
            "name": item["name"],
            "mimeType": item.get("mimeType") or "text/plain",
            "modifiedTime": item.get("modifiedTime") or "2026-03-01T00:00:00Z",
            "parents": parents,
        }
        if item.get("size") is not None:
            meta["size"] = item["size"]
        return meta

    def metadata(self, file_id: str) -> dict[str, Any]:
        self.calls.append("metadata")
        for item in self.files:
            if item.get("folder_id") == file_id:
                return {"id": file_id, "name": item.get("folder") or "Drive"}
        for item in self.files:
            if item["id"] == file_id:
                return {"id": file_id, "name": item.get("name") or "Drive"}
        return {"id": file_id, "name": "Drive"}


def _query_matches(item: dict, query: str) -> bool:
    if "mimeType = 'application/vnd.google-apps.folder'" in query:
        if item.get("mimeType") != "application/vnd.google-apps.folder":
            return False
    if "mimeType != 'application/vnd.google-apps.folder'" in query:
        if item.get("mimeType") == "application/vnd.google-apps.folder":
            return False
    named = re.search(r"name = '([^']*)'", query)
    if named and (item.get("name") or "") != named.group(1):
        return False
    parents = re.findall(r"'([^']+)' in parents", query)
    if parents and item.get("folder_id") not in parents:
        return False
    if "folder-invoices" in query and item.get("folder_id") != "folder-invoices":
        return False
    needles = re.findall(r"(?:fullText|name) contains '([^']*)'", query)
    if not needles:
        return True
    haystack = f"{item.get('name') or ''} {item.get('text') or ''}".lower()
    return any(needle.lower() in haystack for needle in needles)


def install(monkeypatch) -> None:
    monkeypatch.setattr("app.connectors.google_drive.GoogleDriveClient", MemoryDrive)
    monkeypatch.setattr("app.knowledge.sync.GoogleDriveClient", MemoryDrive)
    monkeypatch.setattr("app.tools.basic.drive.GoogleDriveClient", MemoryDrive)
    monkeypatch.setattr("app.tools.drive.GoogleDriveClient", MemoryDrive)
