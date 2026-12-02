"""Turn a document supplied with the user message into text for that turn."""

from __future__ import annotations

import base64
import os

from app.tools.documents import extract_csv, extract_docx_text, extract_pdf_text, extract_spreadsheet, extract_text_file


ATTACHMENT_MAX_CHARS = 80_000
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic")
_TEXT_SUFFIXES = (".txt", ".md")
IMAGE_MAX_COUNT = 5
IMAGE_MAX_BYTES = 7 * 1024 * 1024
_VISIBLE_IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


def prepare_documents(
    documents: list[dict] | None, *, max_chars: int, images: dict[int, tuple[str, bytes]] | None = None
) -> list[dict]:
    """Text of each attachment, sharing one per-message limit. Problems are noted in the text.

    Readable images are put into ``images`` by position, for the current turn only. Their stored text is what later turns see.
    """
    images = {} if images is None else images
    prepared = []
    remaining = max(max_chars, ATTACHMENT_MAX_CHARS)
    for document in documents or []:
        name = str(document.get("name") or "document").strip() or "document"
        mime = str(document.get("mime_type") or "text/plain")
        text = str(document.get("text") or "").strip()
        note = ""
        if not text and (mime.startswith("image/") or name.lower().endswith(_IMAGE_SUFFIXES)):
            image, reason = _image(document, name, mime, len(images))
            if image:
                images[len(prepared)] = image
                note = f"[Image {name} was attached earlier]"
            else:
                note = f"[Image {name} attached but not read: {reason}]"
        elif not text:
            text, reason = _read(document, name, mime)
            if reason:
                note = f"[Could not read {name}: {reason}]"
        body = note or text[:remaining]
        if not note:
            remaining -= len(body)
            if len(body) < len(text):
                marker = f"[PARTIAL: only the first {len(body)} of {len(text)} characters of {name} were included]"
                body = f"{body}\n{marker}".lstrip()
        prepared.append({"name": name, "mime_type": mime, "text": body})
    return prepared


def _image(document: dict, name: str, mime: str, accepted: int) -> tuple[tuple[str, bytes] | None, str]:
    """Return ((mime type, bytes), "") or (None, reason the image is not sent to the model)."""
    kind = mime if mime in _VISIBLE_IMAGES.values() else _VISIBLE_IMAGES.get(os.path.splitext(name.lower())[1])
    if not kind:
        return None, "only png, jpg, webp and gif images can be read"
    if not document.get("data_base64"):
        return None, "no image data was received"
    try:
        raw = base64.b64decode(document["data_base64"])
    except ValueError:
        return None, "the file is corrupt or invalid"
    if not raw:
        return None, "the file is empty"
    if len(raw) > IMAGE_MAX_BYTES:
        return None, "it is over the 7 MB limit"
    if accepted >= IMAGE_MAX_COUNT:
        return None, f"only {IMAGE_MAX_COUNT} images per message are read"
    return (kind, raw), ""


def _read(document: dict, name: str, mime: str) -> tuple[str, str]:
    """Return (text, "") or ("", reason the file could not be read)."""
    if not document.get("data_base64"):
        return "", "no text extracted"
    try:
        raw = base64.b64decode(document["data_base64"])
        if _is_unsupported(raw, name, mime):
            return "", "unsupported file type"
        text = _text_from_bytes(raw, name, mime).strip()
    except Exception:  # extractors raise many different errors on damaged files
        return "", "the file is corrupt or invalid"
    return (text, "") if text else ("", "no text extracted")


def _is_unsupported(data: bytes, name: str, mime: str) -> bool:
    lower = name.lower()
    if mime in {"application/pdf", "text/csv"} or mime.endswith(("wordprocessingml.document", "spreadsheetml.sheet")):
        return False
    if lower.endswith((".pdf", ".docx", ".xlsx", ".csv")):
        return False
    if b"\x00" in data:
        return True
    if mime.startswith("text/") or lower.endswith(_TEXT_SUFFIXES):
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def _text_from_bytes(data: bytes, name: str, mime: str) -> str:
    lower = name.lower()
    if mime == "application/pdf" or lower.endswith(".pdf"):
        return extract_pdf_text(data)
    if lower.endswith(".docx") or mime.endswith("wordprocessingml.document"):
        return extract_docx_text(data)
    if lower.endswith(".xlsx") or mime.endswith("spreadsheetml.sheet"):
        table = extract_spreadsheet(data)
        headers = table.get("headers") or []
        lines = ["\t".join(str(item or "") for item in headers)]
        for row in table.get("rows") or []:
            lines.append("\t".join(str(item or "") for item in row))
        return "\n".join(lines)
    if lower.endswith(".csv") or mime == "text/csv":
        table = extract_csv(data)
        headers = table.get("headers") or []
        lines = ["\t".join(str(item or "") for item in headers)]
        for row in table.get("rows") or []:
            lines.append("\t".join(str(item or "") for item in row))
        return "\n".join(lines)
    return extract_text_file(data)
