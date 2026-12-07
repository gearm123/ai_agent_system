"""Meta's WhatsApp Cloud API."""

from __future__ import annotations

from app.channels import graph
from app.channels.text import send_parts


class WhatsAppError(RuntimeError):
    pass


async def call(token: str, method: str, path: str, payload: dict | None = None) -> dict:
    return await graph.request("WhatsApp", WhatsAppError, token, method, path, payload)


async def send_text(token: str, phone_number_id: str, to: str, text: str) -> None:
    async def one(part: str) -> None:
        await call(token, "POST", f"{phone_number_id}/messages",
                   {"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": part}})

    await send_parts(text, one, WhatsAppError)


async def mark_read(token: str, phone_number_id: str, message_id: str) -> None:
    await call(token, "POST", f"{phone_number_id}/messages",
               {"messaging_product": "whatsapp", "status": "read", "message_id": message_id})
