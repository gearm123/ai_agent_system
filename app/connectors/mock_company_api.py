"""In-memory company API used for demos and tests."""

from __future__ import annotations

from datetime import date

from app.connectors.mock_data import build_catalog
from app.connectors.mock_realty import REALTY_DATASET, realty_request


# Demo leads, the one resource the mock really changes. Kept in memory: a restart resets them.
_LEADS: dict[int, dict] = {
    212: {"id": 212, "name": "Noa Levi", "email": "noa@example.com", "status": "new"},
    213: {"id": 213, "name": "Amir Cohen", "email": "amir@example.com", "status": "contacted"},
}
_LEAD_FIELDS = ("name", "email", "status")


def _leads(method: str, path: str, body: dict) -> dict:
    changes = {key: body[key] for key in _LEAD_FIELDS if key in body}
    if path == "/leads":
        if method == "GET":
            return {"leads": [dict(row) for row in _LEADS.values()]}
        if method != "POST":
            return {"error": f"Mock API cannot {method} /leads"}
        if not changes.get("name"):
            return {"error": "A lead needs a name"}
        new_id = max(_LEADS, default=211) + 1
        _LEADS[new_id] = {"id": new_id, "email": "", "status": "new", **changes}
        return dict(_LEADS[new_id])
    key = path.removeprefix("/leads/")
    row = _LEADS.get(int(key)) if key.isdecimal() else None
    if row is None:
        return {"error": "Lead not found"}
    if method == "PATCH":
        row.update(changes)
    elif method == "DELETE":
        del _LEADS[row["id"]]
        return {"status": "deleted"}
    elif method != "GET":
        return {"error": f"Mock API cannot {method} a lead"}
    return dict(row)


class MockCompanyApi:
    def __init__(self, today: date | None = None, dataset: str = "") -> None:
        self.dataset = dataset
        self.catalog = build_catalog(today)

    async def get_order(self, order_id: str) -> dict | None:
        return _find(self.catalog["orders"], order_id)

    async def search_orders(
        self,
        *,
        customer: str | None = None,
        status: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> list[dict]:
        rows = self.catalog["orders"]
        return [
            row
            for row in rows
            if _customer_ok(row, customer)
            and _status_ok(row, status)
            and _date_ok(row.get("date"), date_from, date_to)
        ]

    async def get_customer(self, customer_id_or_name: str) -> dict | None:
        needle = customer_id_or_name.strip().lower()
        for row in self.catalog["customers"]:
            if row["id"].lower() == needle or needle in row["name"].lower():
                return row
        return None

    async def search_customers(self, query: str) -> list[dict]:
        needle = query.strip().lower()
        return [
            row
            for row in self.catalog["customers"]
            if needle in row["name"].lower() or needle in row["id"].lower() or needle in row["city"].lower()
        ]

    async def search_purchase_orders(
        self,
        *,
        supplier: str | None = None,
        status: str | None = None,
    ) -> list[dict]:
        rows = []
        for row in self.catalog["purchase_orders"]:
            if supplier and supplier.lower() not in row["supplier"].lower():
                continue
            if not _status_ok(row, status):
                continue
            rows.append(row)
        return rows

    async def get_purchase_order(self, po_id: str) -> dict | None:
        return _find(self.catalog["purchase_orders"], po_id)

    async def get_open_invoices(
        self,
        *,
        customer: str | None = None,
        overdue_only: bool = False,
    ) -> list[dict]:
        today = self.catalog["today"]
        rows = []
        for row in self.catalog["invoices"]:
            if row["status"] == "paid":
                continue
            if not _customer_ok(row, customer):
                continue
            overdue = row["due_date"] < today
            item = dict(row)
            item["overdue"] = overdue
            item["days_overdue"] = _days_between(row["due_date"], today) if overdue else 0
            if overdue_only and not overdue:
                continue
            rows.append(item)
        return rows

    async def get_business_summary(self, period: str) -> dict:
        start, end = _period_bounds(period, self.catalog["today"])
        orders = [
            row
            for row in self.catalog["orders"]
            if row["status"] != "cancelled" and _date_ok(row["date"], start, end)
        ]
        invoices = await self.get_open_invoices(overdue_only=True)
        open_pos = await self.search_purchase_orders(status="open")
        return {
            "period": period,
            "date_from": start,
            "date_to": end,
            "orders_count": len(orders),
            "orders_value": round(sum(row["total"] for row in orders), 2),
            "currency": "ILS",
            "overdue_receivables": round(sum(row["total"] for row in invoices), 2),
            "overdue_invoice_count": len(invoices),
            "open_purchase_orders": len(open_pos),
            "open_purchase_order_value": round(sum(row["total"] for row in open_pos), 2),
        }

    async def request(self, method: str, path: str, params: dict | None = None, body: dict | None = None) -> dict:
        method = method.upper()
        if self.dataset == REALTY_DATASET:
            return realty_request(method, path, params or {}, body or {})
        if path == "/leads" or path.startswith("/leads/"):
            return _leads(method, path, body or {})
        if method != "GET":
            return {
                "status": "accepted",
                "method": method,
                "path": path,
                "body": body or {},
                "note": "Mock API recorded the write. No external system was called.",
            }
        params = params or {}
        if path.startswith("/orders/"):
            row = await self.get_order(path.split("/")[-1])
            return row or {"error": "Order not found"}
        if path == "/orders":
            return {"orders": await self.search_orders(customer=params.get("customer"), status=params.get("status"))}
        if path.startswith("/customers/"):
            row = await self.get_customer(path.split("/")[-1])
            return row or {"error": "Customer not found"}
        if path == "/customers":
            return {"customers": await self.search_customers(str(params.get("query") or ""))}
        if path.startswith("/purchase-orders/"):
            row = await self.get_purchase_order(path.split("/")[-1])
            return row or {"error": "Purchase order not found"}
        if path == "/purchase-orders":
            return {
                "purchase_orders": await self.search_purchase_orders(
                    supplier=params.get("supplier"),
                    status=params.get("status"),
                )
            }
        if path == "/invoices":
            return {"invoices": await self.get_open_invoices(customer=params.get("customer"))}
        if path == "/summary":
            return await self.get_business_summary(str(params.get("period") or "month"))
        return {"error": f"Mock API has no handler for {path}"}


def _find(rows: list[dict], row_id: str) -> dict | None:
    for row in rows:
        if row["id"].lower() == row_id.strip().lower():
            return row
    return None


def _customer_ok(row: dict, customer: str | None) -> bool:
    if not customer:
        return True
    needle = customer.strip().lower()
    return row.get("customer_id", "").lower() == needle


def _status_ok(row: dict, status: str | None) -> bool:
    if not status:
        return True
    return row.get("status", "").lower() == status.strip().lower()


def _date_ok(value: str | None, start: str | None, end: str | None) -> bool:
    if not value:
        return False
    if start and value < start:
        return False
    if end and value > end:
        return False
    return True


def _days_between(start_iso: str, end_iso: str) -> int:
    start = date.fromisoformat(start_iso)
    end = date.fromisoformat(end_iso)
    return (end - start).days


def _period_bounds(period: str, today_iso: str) -> tuple[str, str]:
    today = date.fromisoformat(today_iso)
    key = (period or "month").strip().lower()
    if key == "today":
        return today_iso, today_iso
    if key == "week":
        start = today.fromordinal(today.toordinal() - 6)
        return start.isoformat(), today_iso
    if key == "all":
        return "2000-01-01", today_iso
    if len(key) == 7 and key[4] == "-":
        year, month = key.split("-")
        start = date(int(year), int(month), 1)
        if start.month == 12:
            end = date(start.year + 1, 1, 1)
        else:
            end = date(start.year, start.month + 1, 1)
        last = end.fromordinal(end.toordinal() - 1)
        return start.isoformat(), last.isoformat()
    start = date(today.year, today.month, 1)
    return start.isoformat(), today_iso
