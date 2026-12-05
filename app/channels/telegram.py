"""The Telegram Bot API. Errors never carry the request URL, because it holds the token."""

from __future__ import annotations

import asyncio

import httpx

MESSAGE_LIMIT = 4000
SEND_ATTEMPTS = 3


class TelegramError(RuntimeError):
    pass


async def call(token: str, method: str, payload: dict | None = None):
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(f"https://api.telegram.org/bot{token}/{method}", json=payload or {})
        body = response.json()
    except Exception as exc:
        raise TelegramError(f"Telegram {method} failed: {type(exc).__name__}") from None
    if not isinstance(body, dict) or not body.get("ok"):
        reason = body.get("description") if isinstance(body, dict) else None
        raise TelegramError(f"Telegram {method} failed: {reason or response.status_code}")
    return body.get("result")


def split_message(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Parts no longer than the limit, cut at a line or a space where there is one."""
    rest = (text or "").strip()
    parts = []
    while len(rest) > limit:
        cut = rest.rfind("\n", limit // 2, limit + 1)
        if cut < 0:
            cut = rest.rfind(" ", limit // 2, limit + 1)
        if cut < 0:
            cut = limit
        parts.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    if rest:
        parts.append(rest)
    return parts


async def send_text(token: str, chat_id: str, text: str) -> None:
    """Send every part in order. A failed part is retried alone, so earlier parts are not repeated."""
    for part in split_message(text):
        for attempt in range(1, SEND_ATTEMPTS + 1):
            try:
                await call(token, "sendMessage", {"chat_id": chat_id, "text": part})
                break
            except TelegramError:
                if attempt == SEND_ATTEMPTS:
                    raise
                await asyncio.sleep(attempt)
