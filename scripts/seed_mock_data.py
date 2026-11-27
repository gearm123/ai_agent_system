"""Write demo documents you can upload into the Drive folders.

Company records used by the agents already live in the mock API.
This script only writes files under fixtures/generated.
"""

from __future__ import annotations

import io
from pathlib import Path

from docx import Document
from openpyxl import Workbook

from app.connectors.mock_data import build_catalog

ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "generated"


def simple_pdf(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 18 Tf 48 700 Td ({escaped}) Tj ET\n".encode("latin-1", errors="replace")
    objects = [
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n",
        b"2 0 obj<</Type/Pages/Count 1/Kids[3 0 R]>>endobj\n",
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>endobj\n",
        f"4 0 obj<</Length {len(stream)}>>stream\n".encode("ascii") + stream + b"endstream\nendobj\n",
        b"5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\n",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for body in objects:
        offsets.append(len(output))
        output.extend(body)
    xref = len(output)
    output.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(f"trailer<</Size {len(offsets)}/Root 1 0 R>>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(output)


def main() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    catalog = build_catalog()
    (ROOT / "invoice_mismatch.txt").write_text(
        "Supplier: Negev Plastics\nInvoice number: 1882\nPO reference: PO-9001\n"
        "Currency: ILS\nSubtotal: 10683.76\nVAT: 1816.24\nTotal: 12500\n"
        "The purchase order total in the company system is 10000 ILS.\n",
        encoding="utf-8",
    )
    (ROOT / "quote_negev.txt").write_text(
        "Supplier: Negev Plastics\nItem: Graphite gasket pack\nQuantity: 100\n"
        "Unit price: 100 ILS\nLead time: 2 weeks\nPayment terms: Net 30\nValidity: 14 days\n",
        encoding="utf-8",
    )
    (ROOT / "quote_other.txt").write_text(
        "Supplier: Tel Aviv Electronics\nItem: Graphite gasket pack\nQuantity: 100\n"
        "Unit price: 92 ILS\nLead time: \nPayment terms: Net 45\nValidity: 7 days\n",
        encoding="utf-8",
    )
    (ROOT / "supply_contract.txt").write_text(
        "Parties: Demo Manufacturing Ltd and Negev Plastics\n"
        "Start: 2026-01-01\nEnd: 2027-03-01\nRenewal: automatic for one year\n"
        "Notice period: 30 days\nPayment terms: Net 30\n"
        "Termination: either party may terminate for breach after 14 days notice.\n",
        encoding="utf-8",
    )
    (ROOT / "invoice_mismatch.pdf").write_bytes(
        simple_pdf("Invoice 1882 Negev Plastics total 12500 PO-9001")
    )
    document = Document()
    document.add_paragraph("Knowledge note")
    document.add_paragraph("Safety procedure: wear gloves in the workshop.")
    document.add_paragraph("נוהל בטיחות: יש לחבוש כפפות.")
    buffer = io.BytesIO()
    document.save(buffer)
    (ROOT / "safety.docx").write_bytes(buffer.getvalue())

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Orders"
    sheet.append(["order_id", "customer_id", "total"])
    for order in catalog["orders"]:
        sheet.append([order["id"], order["customer_id"], order["total"]])
    workbook.save(ROOT / "orders.xlsx")

    lines = ["id,customer,total,due_date"]
    for invoice in catalog["invoices"]:
        lines.append(f"{invoice['id']},{invoice['customer_id']},{invoice['total']},{invoice['due_date']}")
    (ROOT / "invoices.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote demo files to {ROOT}")
    print(f"Mock customers: {len(catalog['customers'])}. Overdue check date: {catalog['today']}.")


if __name__ == "__main__":
    main()
