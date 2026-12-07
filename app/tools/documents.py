"""Document extractors used by Drive reads and by tools."""

from __future__ import annotations

import io
from typing import Any

import pandas as pd
from docx import Document
from docx.oxml.ns import qn
from openpyxl import load_workbook
from pypdf import PdfReader

_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def extract_pdf_text(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    pages = [(page.extract_text() or "") for page in reader.pages]
    return "\n".join(pages).strip()


def extract_pdf_tables(data: bytes) -> dict[str, Any]:
    import pdfplumber

    tables: list[list[list[str | None]]] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables() or []:
                tables.append(table)
    return {"tables": tables, "count": len(tables)}


def extract_pptx_text(data: bytes) -> str:
    """Slide text in order, with the speaker notes."""
    from pptx import Presentation

    lines: list[str] = []
    for number, slide in enumerate(Presentation(io.BytesIO(data)).slides, start=1):
        lines.append(f"Slide {number}")
        for shape in slide.shapes:
            if shape.has_text_frame:
                lines.extend(line for line in (para.text.strip() for para in shape.text_frame.paragraphs) if line)
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    lines.append("\t".join(cell.text.strip() for cell in row.cells))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                lines.append("Notes: " + notes)
    return "\n".join(lines).strip()


def extract_docx_text(data: bytes) -> str:
    body = Document(io.BytesIO(data)).element.body
    # Walk the XML: document.paragraphs skips content controls (w:sdt) and tables.
    paragraphs = (node for node in body.iter(qn("w:p")) if not _in_fallback(node))
    return "\n".join(_paragraph_text(node) for node in paragraphs).strip()


def _paragraph_text(element: Any) -> str:
    parts: list[str] = []
    for child in element:
        if child.tag in {qn("w:p"), _FALLBACK, qn("w:moveFrom")}:
            continue  # nested paragraphs get their own line; the others repeat text
        if child.tag == qn("w:t"):
            parts.append(child.text or "")
        elif child.tag in {qn("w:tab"), qn("w:ptab")} and element.tag == qn("w:r"):
            parts.append("\t")
        elif child.tag == qn("w:cr") or (child.tag == qn("w:br") and child.get(qn("w:type")) in {None, "textWrapping"}):
            parts.append("\n")
        elif child.tag == qn("w:noBreakHyphen"):
            parts.append("-")
        else:
            parts.append(_paragraph_text(child))
    return "".join(parts)


def _in_fallback(element: Any) -> bool:
    return any(parent.tag == _FALLBACK for parent in element.iterancestors())


def extract_spreadsheet(data: bytes, sheet: str | None = None, max_rows: int = 200) -> dict[str, Any]:
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    name = sheet if sheet and sheet in workbook.sheetnames else workbook.sheetnames[0]
    rows = []
    for index, row in enumerate(workbook[name].iter_rows(values_only=True)):
        if index >= max_rows + 1:
            break
        rows.append([_cell(value) for value in row])
    headers = rows[0] if rows else []
    body = rows[1:] if len(rows) > 1 else []
    return {"sheet": name, "headers": headers, "rows": body, "truncated": len(rows) > max_rows}


def extract_csv(data: bytes, max_rows: int = 200) -> dict[str, Any]:
    frame = pd.read_csv(io.BytesIO(data), nrows=max_rows)
    headers = [str(column) for column in frame.columns]
    rows = frame.astype(object).where(pd.notnull(frame), None).values.tolist()
    return {"headers": headers, "rows": rows}


def extract_text_file(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").strip()


def notebook_text(data: bytes) -> str:
    """Code and markdown from a notebook. Cell outputs are left out."""
    import json

    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, TypeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    parts: list[str] = []
    for cell in payload.get("cells") or []:
        if not isinstance(cell, dict) or cell.get("cell_type") not in {"code", "markdown"}:
            continue
        source = cell.get("source") or ""
        if isinstance(source, list):
            source = "".join(str(item) for item in source)
        source = str(source).strip()
        if not source:
            continue
        label = "Code" if cell.get("cell_type") == "code" else "Note"
        parts.append(f"{label}:\n{source}")
    return "\n\n".join(parts)


def _cell(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (int, float, str, bool)):
        return value
    return str(value)
