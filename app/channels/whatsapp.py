"""Meta's WhatsApp Cloud API. The token travels in a header, so errors never carry it."""

from __future__ import annotations

import httpx

from app.channels.text import send_parts

GRAPH = "https://graph.facebook.com/v23.0"


class WhatsAppError(RuntimeError):
    pass


async def call(token: str, method: str, path: str, payload: dict | None = None) -> dict:
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.request(method, f"{GRAPH}/{path}", headers={"Authorization": f"Bearer {token}"}, json=payload)
        body = response.json()
    except Exception as exc:
        raise WhatsAppError(f"WhatsApp request failed: {type(exc).__name__}") from None
    if response.status_code >= 400 or not isinstance(body, dict):
        reason = ((body.get("error") or {}).get("message") if isinstance(body, dict) else None) or response.status_code
        raise WhatsAppError(f"WhatsApp request failed: {reason}")
    return body


async def send_text(token: str, phone_number_id: str, to: str, text: str) -> None:
    async def one(part: str) -> None:
        await call(token, "POST", f"{phone_number_id}/messages",
                   {"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": part}})

    await send_parts(text, one, WhatsAppError)


async def mark_read(token: str, phone_number_id: str, message_id: str) -> None:
    await call(token, "POST", f"{phone_number_id}/messages",
               {"messaging_product": "whatsapp", "status": "read", "message_id": message_id})
