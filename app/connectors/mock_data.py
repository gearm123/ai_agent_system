"""Demo company records used when COMPANY_API_MODE=mock.

Dates are relative to today so overdue invoices stay overdue.
"""

from __future__ import annotations

from datetime import date, timedelta


def _iso(day: date) -> str:
    return day.isoformat()


def build_catalog(today: date | None = None) -> dict:
    today = today or date.today()
    customers = [
        {
            "id": "C-100",
            "name": "חיפה מתכות בע\"מ (Haifa Metals Ltd)",
            "email": "office@haifa-metals.example",
            "phone": "+972-4-555-0100",
            "city": "Haifa",
        },
        {
            "id": "C-101",
            "name": "נגב פלסטיק (Negev Plastics)",
            "email": "sales@negev-plastics.example",
            "phone": "+972-8-555-0101",
            "city": "Beer Sheva",
        },
        {
            "id": "C-102",
            "name": "תל אביב אלקטרוניקה (Tel Aviv Electronics)",
            "email": "ap@ta-electronics.example",
            "phone": "+972-3-555-0102",
            "city": "Tel Aviv",
        },
        {
            "id": "C-103",
            "name": "Noa Levi Design",
            "email": "noa.levi@example.com",
            "phone": "+972-52-555-0103",
            "city": "Jerusalem",
        },
        {
            "id": "C-104",
            "name": "Cohen & Sons Trading",
            "email": "accounts@cohen-sons.example",
            "phone": "+972-2-555-0104",
            "city": "Jerusalem",
        },
        {
            "id": "C-105",
            "name": "יוסי כהן תעשיות (Yossi Cohen Industries)",
            "email": "yossi.cohen@example.com",
            "phone": "+972-54-555-0105",
            "city": "Holon",
        },
    ]
    products = [
        {"sku": "VLV-200", "name": "Industrial valve 200mm", "price": 480.0, "currency": "ILS"},
        {"sku": "GSK-10", "name": "Graphite gasket pack", "price": 75.0, "currency": "ILS"},
        {"sku": "PMP-50", "name": "Coolant pump 50L", "price": 3200.0, "currency": "ILS"},
        {"sku": "SNS-4", "name": "Pressure sensor", "price": 640.0, "currency": "ILS"},
    ]
    orders = [
        {
            "id": "ORD-2401",
            "customer_id": "C-100",
            "status": "shipped",
            "date": _iso(today - timedelta(days=12)),
            "currency": "ILS",
            "total": 9600.0,
            "items": [{"sku": "VLV-200", "qty": 20, "unit_price": 480.0}],
        },
        {
            "id": "ORD-2402",
            "customer_id": "C-100",
            "status": "confirmed",
            "date": _iso(today - timedelta(days=2)),
            "currency": "ILS",
            "total": 3200.0,
            "items": [{"sku": "PMP-50", "qty": 1, "unit_price": 3200.0}],
        },
        {
            "id": "ORD-2403",
            "customer_id": "C-102",
            "status": "delivered",
            "date": _iso(today - timedelta(days=30)),
            "currency": "ILS",
            "total": 6400.0,
            "items": [{"sku": "SNS-4", "qty": 10, "unit_price": 640.0}],
        },
        {
            "id": "ORD-2404",
            "customer_id": "C-103",
            "status": "confirmed",
            "date": _iso(today - timedelta(days=4)),
            "currency": "ILS",
            "total": 1500.0,
            "items": [{"sku": "GSK-10", "qty": 20, "unit_price": 75.0}],
        },
        {
            "id": "ORD-2405",
            "customer_id": "C-101",
            "status": "cancelled",
            "date": _iso(today - timedelta(days=20)),
            "currency": "ILS",
            "total": 4800.0,
            "items": [{"sku": "VLV-200", "qty": 10, "unit_price": 480.0}],
        },
        {
            "id": "ORD-2406",
            "customer_id": "C-105",
            "status": "shipped",
            "date": _iso(today - timedelta(days=6)),
            "currency": "ILS",
            "total": 1280.0,
            "items": [{"sku": "SNS-4", "qty": 2, "unit_price": 640.0}],
        },
    ]
    purchase_orders = [
        {
            "id": "PO-9001",
            "supplier": "נגב פלסטיק (Negev Plastics)",
            "status": "open",
            "date": _iso(today - timedelta(days=15)),
            "currency": "ILS",
            "total": 10000.0,
            "items": [{"sku": "GSK-10", "qty": 100, "unit_price": 100.0}],
        },
        {
            "id": "PO-9002",
            "supplier": "Tel Aviv Electronics",
            "status": "open",
            "date": _iso(today - timedelta(days=8)),
            "currency": "ILS",
            "total": 6400.0,
            "items": [{"sku": "SNS-4", "qty": 10, "unit_price": 640.0}],
        },
        {
            "id": "PO-9003",
            "supplier": "Haifa Metals Ltd",
            "status": "received",
            "date": _iso(today - timedelta(days=40)),
            "currency": "ILS",
            "total": 4800.0,
            "items": [{"sku": "VLV-200", "qty": 10, "unit_price": 480.0}],
        },
    ]
    invoices = [
        {
            "id": "INV-7001",
            "customer_id": "C-100",
            "order_id": "ORD-2401",
            "status": "open",
            "date": _iso(today - timedelta(days=50)),
            "due_date": _iso(today - timedelta(days=20)),
            "currency": "ILS",
            "total": 9600.0,
        },
        {
            "id": "INV-7002",
            "customer_id": "C-102",
            "order_id": "ORD-2403",
            "status": "open",
            "date": _iso(today - timedelta(days=40)),
            "due_date": _iso(today - timedelta(days=10)),
            "currency": "ILS",
            "total": 6400.0,
        },
        {
            "id": "INV-7003",
            "customer_id": "C-104",
            "order_id": None,
            "status": "open",
            "date": _iso(today - timedelta(days=70)),
            "due_date": _iso(today - timedelta(days=40)),
            "currency": "ILS",
            "total": 4500.0,
        },
        {
            "id": "INV-7004",
            "customer_id": "C-103",
            "order_id": "ORD-2404",
            "status": "open",
            "date": _iso(today - timedelta(days=4)),
            "due_date": _iso(today + timedelta(days=26)),
            "currency": "ILS",
            "total": 1500.0,
        },
        {
            "id": "INV-7005",
            "customer_id": "C-105",
            "order_id": "ORD-2406",
            "status": "paid",
            "date": _iso(today - timedelta(days=6)),
            "due_date": _iso(today + timedelta(days=24)),
            "currency": "ILS",
            "total": 1280.0,
        },
    ]
    faq = [
        {
            "id": "FAQ-1",
            "question": "What is the standard payment term?",
            "answer": "Net 30 from the invoice date, unless the order says otherwise.",
        },
        {
            "id": "FAQ-2",
            "question": "How are deliveries scheduled?",
            "answer": "Shipped orders leave the warehouse within two business days.",
        },
        {
            "id": "FAQ-3",
            "question": "מה עושים כשחשבונית לא תואמת להזמנת הרכש?",
            "answer": "השוו סכום, מטבע וכמות. פער מעל הסף דורש אישור לפני תשלום.",
        },
        {
            "id": "FAQ-4",
            "question": "Who can approve a supplier payment?",
            "answer": "A finance manager approves payments. The invoice clerk only prepares the match.",
        },
    ]
    return {
        "customers": customers,
        "products": products,
        "orders": orders,
        "purchase_orders": purchase_orders,
        "invoices": invoices,
        "faq": faq,
        "today": _iso(today),
    }
