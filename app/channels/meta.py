"""The Send API for Messenger and Instagram Direct. Both go through the Facebook Page, with its token."""

from __future__ import annotations

import httpx

from app.channels import graph
from app.channels.text import send_parts


class MetaError(RuntimeError):
    pass


async def call(token: str, method: str, path: str, payload: dict | None = None) -> dict:
    return await graph.request("Meta", MetaError, token, method, path, payload)


async def access_token(params: dict) -> str:
    """A token from Meta's OAuth endpoint. The app secret is in the query, so errors never carry the URL."""
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(f"{graph.GRAPH}/oauth/access_token", params=params)
        token = response.json()["access_token"]
    except Exception as exc:
        raise MetaError(f"Meta request failed: {type(exc).__name__}") from None
    return str(token)


async def send_text(token: str, page_id: str, channel: str, to: str, text: str) -> None:
    async def one(part: str) -> None:
        payload = {"recipient": {"id": to}, "message": {"text": part}}
        if channel == "messenger":
            payload["messaging_type"] = "RESPONSE"
        await call(token, "POST", f"{page_id}/messages", payload)

    # Messenger takes 2000 characters; Instagram takes 1000 bytes, which is about 500 Hebrew letters.
    limit = {"limit": 1000, "in_bytes": True} if channel == "instagram" else {"limit": 2000}
    await send_parts(text, one, MetaError, **limit)
