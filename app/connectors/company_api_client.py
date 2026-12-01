"""Live company REST client. Paths match the mock API."""

from __future__ import annotations

import base64
from typing import Any

import httpx

from app.config import Settings


class LiveCompanyApi:
    def __init__(self, settings: Settings) -> None:
        self.base = settings.company_api_base_url.rstrip("/")
        self.token = settings.company_api_token
        self.auth = (settings.company_api_auth or "bearer").strip()

    async def get_order(self, order_id: str) -> dict | None:
        return await self._get(f"/orders/{order_id}")

    async def search_orders(self, **params: Any) -> list[dict]:
        payload = await self._get("/orders", params=_drop_empty(params))
        return _rows(payload, "orders")

    async def get_customer(self, customer_id_or_name: str) -> dict | None:
        return await self._get("/customers/" + customer_id_or_name)

    async def search_customers(self, query: str) -> list[dict]:
        payload = await self._get("/customers", params={"query": query})
        return _rows(payload, "customers")

    async def search_purchase_orders(self, **params: Any) -> list[dict]:
        payload = await self._get("/purchase-orders", params=_drop_empty(params))
        return _rows(payload, "purchase_orders")

    async def get_purchase_order(self, po_id: str) -> dict | None:
        return await self._get(f"/purchase-orders/{po_id}")

    async def get_open_invoices(self, **params: Any) -> list[dict]:
        payload = await self._get("/invoices", params=_drop_empty(params))
        return _rows(payload, "invoices")

    async def get_business_summary(self, period: str) -> dict:
        payload = await self._get("/summary", params={"period": period})
        return payload or {"error": "Empty summary"}

    async def request(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        body: dict | None = None,
    ) -> dict:
        return await self._send(method, path, params=params, body=body)

    async def _get(self, path: str, params: dict | None = None) -> Any:
        return await self._send("GET", path, params=params)

    async def _send(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        body: dict | None = None,
    ) -> Any:
        if not self.base:
            return {"error": "Company API is not configured"}
        url = self.base + (path if path.startswith("/") else f"/{path}")
        headers = {}
        if self.token:
            style, _, name = self.auth.partition(":")
            style, name = style.strip().lower(), name.strip()
            if style == "header" and name:
                headers[name] = self.token
            elif style == "query" and name:
                params = {**(params or {}), name: self.token}
            elif style == "basic":
                headers["Authorization"] = "Basic " + base64.b64encode(self.token.encode("utf-8")).decode("ascii")
            elif style != "none":
                headers["Authorization"] = f"Bearer {self.token}"
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.request(method.upper(), url, params=params, json=body, headers=headers)
        if response.status_code >= 400:
            return {"error": f"Company API returned {response.status_code}", "body": response.text[:1000]}
        if not response.content:
            return {"status": "ok"}
        try:
            return response.json()
        except ValueError:
            return {"result": response.text[:4000]}


def _drop_empty(params: dict) -> dict:
    return {key: value for key, value in params.items() if value is not None and value != ""}


def _rows(payload: Any, key: str) -> list[dict]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        if "error" in payload:
            return [payload]
        value = payload.get(key)
        if isinstance(value, list):
            return value
    return []
