"""The LINE Messaging API. Errors never carry the access token."""

from __future__ import annotations

import base64
import hashlib
import hmac

import httpx

BASE = "https://api.line.me/v2/bot"


class LineError(RuntimeError):
    """status is LINE's HTTP status, or None when no answer came back."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def signature(secret: str, body: bytes) -> str:
    """X-Line-Signature: base64 of the HMAC-SHA256 of the raw body with the channel secret."""
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


async def call(token: str, method: str, path: str, data: dict | None = None, retry_key: str = "") -> dict:
    """path is under /v2/bot, such as message/push."""
    headers = {"Authorization": f"Bearer {token}"}
    if retry_key:
        headers["X-Line-Retry-Key"] = retry_key
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.request(method, f"{BASE}/{path}", headers=headers, json=data)
    except Exception as exc:
        raise LineError(f"LINE request failed: {type(exc).__name__}") from None
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code >= 300:
        reason = body.get("message") if isinstance(body, dict) else None
        raise LineError(f"LINE request failed: {reason or response.status_code}", response.status_code)
    return body if isinstance(body, dict) else {}
