"""Requests to Meta's Graph API. The token travels in a header, so errors never carry it."""

from __future__ import annotations

import httpx

GRAPH = "https://graph.facebook.com/v23.0"


async def request(label: str, error: type[Exception], token: str, method: str, path: str, payload: dict | None = None) -> dict:
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.request(method, f"{GRAPH}/{path}", headers={"Authorization": f"Bearer {token}"}, json=payload)
        body = response.json()
    except Exception as exc:
        raise error(f"{label} request failed: {type(exc).__name__}") from None
    if response.status_code >= 400 or not isinstance(body, dict):
        reason = ((body.get("error") or {}).get("message") if isinstance(body, dict) else None) or response.status_code
        raise error(f"{label} request failed: {reason}")
    return body
