"""Thin Google Drive client. Calls are synchronous; tools run them in a thread."""

from __future__ import annotations

import io
import json
from typing import Any

from app.companies import (
    company_drive_folders,
    company_service_account,
    connection_needs_reconnect,
    google_refresh,
)
from app.config import Settings

DRIVE_SCOPE = ["https://www.googleapis.com/auth/drive"]
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
DOWNLOAD_CHUNK_BYTES = 1024 * 1024  # the library's default would take 100 MB before the limit is checked

GOOGLE_DOC = "application/vnd.google-apps.document"
GOOGLE_SHEET = "application/vnd.google-apps.spreadsheet"
EXPORTS = {
    GOOGLE_DOC: "text/plain",
    GOOGLE_SHEET: "text/csv",
    "application/vnd.google-apps.presentation": "text/plain",
}


class DriveNotConfigured(RuntimeError):
    pass


class GoogleDriveClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._service = None
        self.max_download_bytes = MAX_DOWNLOAD_BYTES
        self.incomplete = False  # set when Google could not search every shared drive

    def close(self) -> None:
        if self._service is not None:
            self._service.close()
            self._service = None

    def configured(self) -> bool:
        if google_refresh():
            return True
        raw, _user = company_service_account()
        if raw.strip() and company_drive_folders():
            return True
        return connection_needs_reconnect("google")

    def folder_id(self, folder_key: str) -> str:
        folders = company_drive_folders()
        if folder_key not in folders:
            raise DriveNotConfigured(f"Drive folder '{folder_key}' is not configured.")
        return folders[folder_key]

    def search(
        self,
        query: str,
        *,
        folder_ids: list[str],
        mime_type: str | None,
        modified_after: str | None,
        max_results: int,
    ) -> list[dict[str, Any]]:
        clauses = []
        if folder_ids:
            parents = " or ".join(f"'{item}' in parents" for item in folder_ids)
            clauses.append(f"({parents})")
        safe = query.replace("\\", "\\\\").replace("'", "\\'")
        clauses.append(f"(fullText contains '{safe}' or name contains '{safe}')")
        if mime_type:
            clauses.append(f"mimeType = '{mime_type}'")
        if modified_after:
            clauses.append(f"modifiedTime > '{modified_after}'")
        clauses.append("trashed = false")
        return self._list(" and ".join(clauses), max_results)

    def list_folder(self, folder_id: str, max_results: int) -> list[dict[str, Any]]:
        query = f"'{folder_id}' in parents and trashed = false"
        return self._list(query, max_results)

    def query_page(
        self,
        query: str,
        page_size: int,
        page_token: str | None = None,
        order_by: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        kwargs: dict[str, Any] = {
            "q": query,
            "pageSize": max(1, min(page_size, 100)),
            "fields": "nextPageToken, incompleteSearch, files(id,name,mimeType,size,modifiedTime,parents,owners(displayName,emailAddress))",
            "corpora": "allDrives",
            "supportsAllDrives": True,
            "includeItemsFromAllDrives": True,
        }
        if page_token:
            kwargs["pageToken"] = page_token
        if order_by:
            kwargs["orderBy"] = order_by
        response = self._api().files().list(**kwargs).execute()
        if response.get("incompleteSearch"):
            self.incomplete = True
        return list(response.get("files") or []), response.get("nextPageToken")

    def metadata(self, file_id: str) -> dict[str, Any]:
        return (
            self._api()
            .files()
            .get(fileId=file_id, fields="id,name,mimeType,modifiedTime,parents,size", supportsAllDrives=True)
            .execute()
        )

    def download(self, file_id: str, mime_type: str) -> bytes:
        service = self._api()
        if mime_type in EXPORTS:
            request = service.files().export_media(fileId=file_id, mimeType=EXPORTS[mime_type])
        else:
            request = service.files().get_media(fileId=file_id, supportsAllDrives=True)
        from googleapiclient.http import MediaIoBaseDownload

        buffer = io.BytesIO()
        downloader = MediaIoBaseDownload(buffer, request, chunksize=DOWNLOAD_CHUNK_BYTES)
        done = False
        while not done:
            _, done = downloader.next_chunk()
            if buffer.tell() > self.max_download_bytes:
                raise ValueError("File is larger than the download limit.")
        return buffer.getvalue()

    def upload(self, *, folder_id: str, name: str, content: bytes, mime_type: str) -> dict[str, Any]:
        from googleapiclient.http import MediaInMemoryUpload

        media = MediaInMemoryUpload(content, mimetype=mime_type, resumable=False)
        body = {"name": name, "parents": [folder_id], "mimeType": mime_type}
        return (
            self._api()
            .files()
            .create(body=body, media_body=media, fields="id,name,mimeType", supportsAllDrives=True)
            .execute()
        )

    def move(self, file_id: str, target_folder_id: str) -> dict[str, Any]:
        current = self.metadata(file_id)
        parents = ",".join(current.get("parents") or [])
        return (
            self._api()
            .files()
            .update(
                fileId=file_id,
                addParents=target_folder_id,
                removeParents=parents,
                fields="id,name,parents",
                supportsAllDrives=True,
            )
            .execute()
        )

    def create_draft_document(self, *, folder_id: str, title: str, content: str) -> dict[str, Any]:
        from googleapiclient.http import MediaInMemoryUpload

        media = MediaInMemoryUpload(content.encode("utf-8"), mimetype="text/plain", resumable=False)
        body = {
            "name": title,
            "parents": [folder_id],
            "mimeType": "application/vnd.google-apps.document",
        }
        return (
            self._api()
            .files()
            .create(body=body, media_body=media, fields="id,name,mimeType", supportsAllDrives=True)
            .execute()
        )

    def _list(self, query: str, max_results: int) -> list[dict[str, Any]]:
        response = (
            self._api()
            .files()
            .list(
                q=query,
                pageSize=max(1, min(max_results, 50)),
                fields="files(id,name,mimeType,modifiedTime,parents)",
                corpora="allDrives",
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        return list(response.get("files") or [])

    def _api(self):
        if self._service is None:
            if connection_needs_reconnect("google") and not google_refresh():
                raise DriveNotConfigured("Google needs to be reconnected.")
            token = google_refresh()
            if token:
                from app.connectors.google_workspace import user_service

                self._service = user_service(self.settings, token, DRIVE_SCOPE, "drive", "v3")
            else:
                raw, _user = company_service_account()
                if not raw.strip():
                    raise DriveNotConfigured("Drive is not configured")
                from google.oauth2 import service_account
                from googleapiclient.discovery import build

                info = json.loads(raw)
                credentials = service_account.Credentials.from_service_account_info(info, scopes=DRIVE_SCOPE)
                self._service = build("drive", "v3", credentials=credentials, cache_discovery=False)
        return self._service
