"""Known documents. Tests assert these facts, not the wording of an answer."""

from __future__ import annotations

from pathlib import Path

DOCS = Path(__file__).resolve().parent / "docs"

INVOICE_101 = """Invoice 101
Supplier: Alumco Ltd
Invoice number: 101
PO reference: PO-101
Currency: ILS
Total: 10,000
Issue date: 2026-01-10
The amount matches purchase order PO-101 exactly.
"""

INVOICE_102 = """Invoice 102
Supplier: Alumco Ltd
Invoice number: 102
PO reference: PO-102
Currency: ILS
Total: 8,400
Issue date: 2026-01-18
The amount matches purchase order PO-102 exactly.
"""

INVOICE_103 = """Invoice 103
Supplier: Alumco Ltd
Invoice number: 103
PO reference: PO-103
Currency: ILS
Total: 3,200
Issue date: 2026-02-02
The amount matches purchase order PO-103 exactly.
"""

INVOICE_557 = """Invoice 557
Supplier: Alumco Ltd
Invoice number: 557
PO reference: PO-557
Currency: ILS
Total: 48,200
Issue date: 2026-02-14
Due date: 2026-03-14
The purchase order total is 46,346 ILS. This invoice is 4% above the purchase order.
"""

QUOTE_NEGEV = """Quote from Negev Plastics
Item: graphite gasket pack
Unit price: 72 ILS
Lead time: 14 days
Valid until: 2026-04-01
"""

QUOTE_HAIFA = """Quote from Haifa Metals
Item: graphite gasket pack
Unit price: 80 ILS
Lead time: 5 days
Valid until: 2026-04-01
"""

QUOTE_ALUMCO = """Quote from Alumco Ltd
Item: graphite gasket pack
Unit price: 68 ILS
Lead time: 21 days
Valid until: 2026-04-15
"""

CONTRACT_ALUMCO = """Supply agreement between Acme Test and Alumco Ltd.
Renewal date: 2027-03-01
Notice period: 60 days
Notice must be given by 2026-12-31.
Termination: either party may end the agreement at renewal by written notice.
"""

CONTRACT_NEGEV = """Framework contract between Acme Test and Negev Plastics.
Renewal date: 2026-09-01
Notice period: 30 days
Notice must be given by 2026-08-02.
Unusual termination clause: either party may terminate within 7 days if a named key person leaves the supplier.
"""

POLICY_RETURNS = """Returns procedure
A customer may return unused goods within 14 days.
Receipts are required over 100 ILS.
Refunds go back to the original payment method.
"""

POLICY_VACATION = """מדיניות חופשה / Vacation policy
Employees accrue 12 vacation days per year.
בקשת חופשה מוגשת לפחות 7 ימים מראש.
Vacation requests are submitted at least 7 days ahead.
"""

def blank_pdf() -> bytes:
    import io

    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def write_files() -> None:
    DOCS.mkdir(parents=True, exist_ok=True)
    mapping = {
        "invoice_101.txt": INVOICE_101,
        "invoice_102.txt": INVOICE_102,
        "invoice_103.txt": INVOICE_103,
        "invoice_557.txt": INVOICE_557,
        "quote_negev.txt": QUOTE_NEGEV,
        "quote_haifa.txt": QUOTE_HAIFA,
        "quote_alumco.txt": QUOTE_ALUMCO,
        "contract_alumco.txt": CONTRACT_ALUMCO,
        "contract_negev.txt": CONTRACT_NEGEV,
        "policy_returns.txt": POLICY_RETURNS,
        "policy_vacation.txt": POLICY_VACATION,
    }
    for name, text in mapping.items():
        (DOCS / name).write_text(text, encoding="utf-8")
    (DOCS / "scan_0042.pdf").write_bytes(blank_pdf())


def drive_files() -> list[dict]:
    write_files()
    rows = [
        ("inv-101", "invoice_101.txt", "Invoices", "folder-invoices", "text/plain", INVOICE_101),
        ("inv-102", "invoice_102.txt", "Invoices", "folder-invoices", "text/plain", INVOICE_102),
        ("inv-103", "invoice_103.txt", "Invoices", "folder-invoices", "text/plain", INVOICE_103),
        ("inv-557", "invoice_557.txt", "Invoices", "folder-invoices", "text/plain", INVOICE_557),
        ("scan-0042", "scan_0042.pdf", "Invoices", "folder-invoices", "application/pdf", ""),
        ("quote-negev", "quote_negev.txt", "Quotes", "folder-quotes", "text/plain", QUOTE_NEGEV),
        ("quote-haifa", "quote_haifa.txt", "Quotes", "folder-quotes", "text/plain", QUOTE_HAIFA),
        ("quote-alumco", "quote_alumco.txt", "Quotes", "folder-quotes", "text/plain", QUOTE_ALUMCO),
        ("contract-alumco", "contract_alumco.txt", "Contracts", "folder-contracts", "text/plain", CONTRACT_ALUMCO),
        ("contract-negev", "contract_negev.txt", "Contracts", "folder-contracts", "text/plain", CONTRACT_NEGEV),
        ("policy-returns", "returns_procedure.txt", "Knowledge", "folder-knowledge", "text/plain", POLICY_RETURNS),
        ("policy-vacation", "vacation_policy.txt", "Knowledge", "folder-knowledge", "text/plain", POLICY_VACATION),
    ]
    files = []
    for item_id, name, folder, folder_id, mime, text in rows:
        data = blank_pdf() if name.endswith(".pdf") else text.encode()
        files.append(
            {
                "id": item_id,
                "name": name,
                "folder": folder,
                "folder_id": folder_id,
                "mimeType": mime,
                "modifiedTime": "2026-03-01T10:00:00Z",
                "text": text,
                "data": data,
            }
        )
    return files
