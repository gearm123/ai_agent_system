"""DOCX text inside content controls (w:sdt) and tables is extracted in document order."""

import io

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from app.tools.documents import extract_docx_text


def test_extracts_content_controls_and_tables_in_order():
    document = Document()
    document.add_paragraph("Before")
    block = parse_xml(
        f"<w:sdt {nsdecls('w')}><w:sdtContent>"
        "<w:p><w:r><w:t>Inside control</w:t></w:r></w:p>"
        "<w:p><w:r><w:t xml:space='preserve'>Name: </w:t></w:r>"
        "<w:sdt><w:sdtContent><w:r><w:t>Victoria</w:t></w:r></w:sdtContent></w:sdt></w:p>"
        "</w:sdtContent></w:sdt>"
    )
    document.element.body.sectPr.addprevious(block)
    document.add_table(rows=1, cols=1).cell(0, 0).text = "In table"
    document.add_paragraph("After")
    buffer = io.BytesIO()
    document.save(buffer)

    assert extract_docx_text(buffer.getvalue()) == "Before\nInside control\nName: Victoria\nIn table\nAfter"
