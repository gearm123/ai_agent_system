"""The Telegram Bot API. Errors never carry the request URL, because it holds the token."""

from __future__ import annotations

import httpx

from app.channels.text import send_parts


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


async def send_text(token: str, chat_id: str, text: str) -> None:
    await send_parts(text, lambda part: call(token, "sendMessage", {"chat_id": chat_id, "text": part}), TelegramError)
