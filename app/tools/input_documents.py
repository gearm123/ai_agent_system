"""Turn a document supplied with the user message into text for that turn."""

from __future__ import annotations

import base64

from app.tools.documents import extract_csv, extract_docx_text, extract_pdf_text, extract_spreadsheet, extract_text_file


def prepare_documents(documents: list[dict] | None, *, max_chars: int) -> list[dict]:
    prepared = []
    for document in documents or []:
        name = str(document.get("name") or "document").strip() or "document"
        mime = str(document.get("mime_type") or "text/plain")
        text = document.get("text")
        if not text and document.get("data_base64"):
            raw = base64.b64decode(document["data_base64"])
            text = _text_from_bytes(raw, name, mime)
        body = str(text or "").strip()
        if len(body) > max_chars:
            body = body[:max_chars]
        prepared.append({"name": name, "mime_type": mime, "text": body})
    return prepared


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
