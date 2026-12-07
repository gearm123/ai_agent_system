"""Plain text from a downloaded file: the one set of extractors Drive files and mail attachments share."""

from __future__ import annotations

from app.tools.documents import (
    extract_csv,
    extract_docx_text,
    extract_pdf_text,
    extract_pptx_text,
    extract_spreadsheet,
    extract_text_file,
    notebook_text,
)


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
