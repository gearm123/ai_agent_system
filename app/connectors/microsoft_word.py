"""Word documents in OneDrive and SharePoint: the whole .docx is downloaded, edited with python-docx and uploaded as a
new version of the same file. Calls are synchronous. Nothing here deletes a file."""

from __future__ import annotations

import io
import re
import zipfile
from typing import Any
from urllib.parse import quote

import httpx

from app.connectors.microsoft_drive import MicrosoftDriveClient, join_id, split_id
from app.connectors.microsoft_graph import GRAPH, GraphNotConfigured

MAX_DOCX_BYTES = 10 * 1024 * 1024
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
LOCKED = (
    "The document is open in Word by someone else, or checked out, so it is locked. Nothing was changed. "
    "Ask them to close it, or try again in a moment."
)
OLE_MAGIC = b"\xd0\xcf\x11\xe0"  # what a password-protected .docx looks like: not a zip at all


class WordLocked(RuntimeError):
    pass


class WordRefused(RuntimeError):
    """The file or the request is not one these tools may touch. The message is meant for the model."""


def open_document(data: bytes):
    """The python-docx document of these bytes, or WordRefused for a protected or damaged file."""
    from docx import Document

    if data[:4] == OLE_MAGIC:
        raise WordRefused("The document is password-protected, so it cannot be edited. Nothing was changed.")
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise WordRefused("That is not a readable .docx file.")
    try:
        return Document(io.BytesIO(data))
    except Exception:
        raise WordRefused("That is not a readable .docx file.") from None


class WordClient(MicrosoftDriveClient):
    max_download_bytes = MAX_DOCX_BYTES

    def _send(
        self, method: str, path: str, data: bytes | None = None, params: dict | None = None, etag: str | None = None
    ) -> dict[str, Any]:
        if not self.configured():
            raise GraphNotConfigured("Microsoft 365 is not configured.")
        headers = {"Authorization": "Bearer " + self._access_token()}
        if data is not None:
            headers["Content-Type"] = DOCX_MIME
        if etag:
            headers["If-Match"] = etag
        response = httpx.request(method, GRAPH + path, content=data, params=params, headers=headers, timeout=120)
        if response.status_code == 423:
            raise WordLocked(LOCKED)
        if response.status_code == 412:
            raise WordRefused("The document was changed by someone else while it was being edited. Nothing was changed. Try again.")
        if response.status_code == 409:
            raise WordRefused("A file with that name already exists there. Nothing was changed.")
        if response.status_code >= 400:
            raise RuntimeError(f"Microsoft Graph returned {response.status_code}")
        return response.json() if response.content else {}

    def open_file(self, file_id: str, limits: dict[str, str]) -> tuple[str, str, str, dict]:
        """drive id, item id, name and metadata of a .docx this company allows, or WordRefused."""
        from app.knowledge.onedrive import resolve_folders

        drive_id, item = split_id(file_id)
        drive_id = drive_id or self.my_drive()["id"]
        row = self.metadata(drive_id, item)
        name = row.get("name") or item
        if "file" not in row:
            raise WordRefused("That is a folder, not a document.")
        if not name.lower().endswith(".docx"):
            raise WordRefused("Only .docx documents can be edited.")
        if int(row.get("size") or 0) > MAX_DOCX_BYTES:
            raise WordRefused(f"The document is larger than {MAX_DOCX_BYTES // (1024 * 1024)} MB, so it is not edited.")
        if (row.get("publication") or {}).get("level") == "checkout":
            raise WordLocked(LOCKED)
        if limits and join_id(drive_id, (row.get("parentReference") or {}).get("id") or "") not in resolve_folders(self, limits):
            raise WordRefused("That document is outside the OneDrive folder limits.")
        return drive_id, item, name, row

    def check_folder(self, folder_id: str, limits: dict[str, str]) -> tuple[str, str]:
        from app.knowledge.onedrive import resolve_folders

        drive_id, item = split_id(folder_id)
        drive_id = drive_id or self.my_drive()["id"]
        if not item:
            raise WordRefused("Say which folder, with a folder_id from the OneDrive tools.")
        if "folder" not in self.metadata(drive_id, item):
            raise WordRefused("That is not a folder.")
        if limits and join_id(drive_id, item) not in resolve_folders(self, limits):
            raise WordRefused("That folder is outside the OneDrive folder limits.")
        return drive_id, item

    def current_version(self, drive_id: str, item: str) -> str | None:
        """The id of the file's current version, which Graph lists first. None when there is no version history."""
        rows = self._send("GET", f"/drives/{drive_id}/items/{quote(item)}/versions").get("value") or []
        return str(rows[0]["id"]) if rows and rows[0].get("id") else None

    def upload(self, drive_id: str, item: str, data: bytes, etag: str | None) -> dict[str, Any]:
        """A new version of the same file."""
        return self._send("PUT", f"/drives/{drive_id}/items/{quote(item)}/content", data=data, etag=etag)

    def create(self, drive_id: str, folder: str, name: str, data: bytes) -> dict[str, Any]:
        """A new file; an existing one with the same name is never replaced."""
        return self._send(
            "PUT", f"/drives/{drive_id}/items/{quote(folder)}:/{quote(name)}:/content",
            data=data, params={"@microsoft.graph.conflictBehavior": "fail"},
        )

    def restore_version(self, drive_id: str, item: str, version: str) -> None:
        self._send("POST", f"/drives/{drive_id}/items/{quote(item)}/versions/{quote(version)}/restoreVersion")


# --- editing ---------------------------------------------------------------------------------------------


def _paragraphs(container) -> list:
    found = list(container.paragraphs)
    for table in getattr(container, "tables", []):
        for row in table.rows:
            for cell in row.cells:
                found.extend(_paragraphs(cell))
    return found


def all_paragraphs(document) -> list:
    """Body, tables, headers and footers. A cell merged across columns is seen once."""
    found = _paragraphs(document)
    for section in document.sections:
        for part in (section.header, section.footer, section.first_page_header, section.first_page_footer):
            found.extend(_paragraphs(part))
    unique, seen = [], set()
    for paragraph in found:
        if id(paragraph._p) not in seen:
            seen.add(id(paragraph._p))
            unique.append(paragraph)
    return unique


def replace_in_paragraph(paragraph, find: str, replacement: str) -> int:
    """Replace every find in the paragraph, even when Word split it over several runs. Only the matched text changes;
    the runs and their formatting stay."""
    runs = paragraph.runs
    text = "".join(run.text for run in runs)
    starts = [m.start() for m in re.finditer(re.escape(find), text)] if find else []
    for start in reversed(starts):
        spans, at = [], 0
        for run in paragraph.runs:
            spans.append((at, at + len(run.text)))
            at += len(run.text)
        end = start + len(find)
        touched = [i for i, (a, b) in enumerate(spans) if a < end and b > start]
        first, last = touched[0], touched[-1]
        runs = paragraph.runs
        head = runs[first].text[: start - spans[first][0]]
        tail = runs[last].text[end - spans[last][0] :]
        for i in touched[1:-1] if len(touched) > 2 else []:
            runs[i].text = ""
        if first == last:
            runs[first].text = head + replacement + tail
        else:
            runs[first].text = head + replacement
            runs[last].text = tail
    return len(starts)


def replace_text(document, find: str, replacement: str) -> int:
    return sum(replace_in_paragraph(p, find, replacement) for p in all_paragraphs(document))


def fill_placeholders(document, values: dict[str, Any]) -> int:
    """Fill {{name}} (also {{ name }}). Returns how many placeholders were filled."""
    total = 0
    for name, value in values.items():
        for token in ("{{" + name + "}}", "{{ " + name + " }}"):
            total += replace_text(document, token, "" if value is None else str(value))
    return total


def leftover_placeholders(document) -> list[str]:
    names = {m.group(1) for p in all_paragraphs(document) for m in re.finditer(r"\{\{\s*([\w .-]+?)\s*\}\}", p.text)}
    return sorted(names)


def to_bytes(document) -> bytes:
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()
