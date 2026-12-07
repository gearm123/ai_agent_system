"""Plain text from a downloaded file: the one set of extractors Drive files and mail attachments share."""

from __future__ import annotations

from app.connectors.attachment_limits import ATTACHMENT_BYTES
from app.tools.documents import (
    extract_csv,
    extract_docx_text,
    extract_pdf_text,
    extract_pptx_text,
    extract_spreadsheet,
    extract_text_file,
    notebook_text,
)


IMAGE_NAMES = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".heic", ".tif", ".tiff")


def attachment_body_text(name: str, mime: str, data: bytes) -> str:
    """Text of a mail attachment. Media, oversized and unreadable files give an empty string."""
    kind = (mime or "").split(";")[0].strip().lower()
    if not data or len(data) > ATTACHMENT_BYTES or kind.startswith(("image/", "video/", "audio/")):
        return ""
    if name.lower().endswith(IMAGE_NAMES) or data.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8")):
        return ""
    return file_text(_sniffed_name(name, data), kind, data)


def _sniffed_name(name: str, data: bytes) -> str:
    """A name with the right extension when only the bytes say what the file is (Gmail gives no name by id)."""
    if name.lower().endswith((".pdf", ".docx", ".xlsx", ".pptx", ".csv", ".txt")):
        return name
    if data.startswith(b"%PDF"):
        return name + ".pdf"
    if data.startswith(b"PK"):
        import io
        import zipfile

        try:
            members = set(zipfile.ZipFile(io.BytesIO(data)).namelist())
        except zipfile.BadZipFile:
            return name
        for marker, extension in (("word/document.xml", ".docx"), ("xl/workbook.xml", ".xlsx"), ("ppt/presentation.xml", ".pptx")):
            if marker in members:
                return name + extension
    return name


def table_text(table: dict) -> str:
    headers = table.get("headers") or []
    lines = ["\t".join(str(item or "") for item in headers)]
    for row in table.get("rows") or []:
        lines.append("\t".join(str(item or "") for item in row))
    return "\n".join(lines)


def file_text(name: str, mime: str, data: bytes) -> str:
    lowered = name.lower()
    if mime == "application/vnd.google-apps.document" or mime.startswith("text/"):
        return extract_text_file(data)
    if mime in {"application/vnd.google-apps.spreadsheet", "text/csv"} or lowered.endswith(".csv"):
        return table_text(extract_csv(data))
    if lowered.endswith(".xlsx") or mime.endswith("spreadsheetml.sheet"):
        return table_text(extract_spreadsheet(data))
    if lowered.endswith(".docx") or mime.endswith("wordprocessingml.document"):
        return extract_docx_text(data)
    if lowered.endswith(".pptx") or mime.endswith("presentationml.presentation"):
        return extract_pptx_text(data)
    if lowered.endswith(".ipynb") or mime in {"application/vnd.google.colaboratory", "application/x-ipynb+json"}:
        parsed = notebook_text(data)
        if parsed:
            return parsed
    if mime == "application/pdf" or lowered.endswith(".pdf"):
        return extract_pdf_text(data)
    try:
        return extract_text_file(data)
    except Exception:
        return ""
