"""Outbound channel adapters. An unconfigured channel records a failure and does not raise a network call."""

from __future__ import annotations

import asyncio

import httpx

from app.config import Settings
from app.connectors.imap_smtp import MailClient


class ChannelNotConfigured(RuntimeError):
    pass


async def send_email(settings: Settings, to: str, body: str, data: dict) -> None:
    address = (to or data.get("to") or data.get("email") or "").strip()
    if not address or not settings.smtp_configured:
        raise ChannelNotConfigured("Email is not configured for this user.")
    subject = str(data.get("subject") or "Message")
    extra = {"html": str(data["html"])} if data.get("html") else {}
    await asyncio.to_thread(
        MailClient(settings).send,
        to=address,
        subject=subject,
        body=body,
        cc=None,
        **extra,
    )


async def send_whatsapp(settings: Settings, to: str, body: str) -> None:
    address = (to or "").strip()
    if not address or not settings.whatsapp_token.strip() or not settings.whatsapp_phone_id.strip():
        raise ChannelNotConfigured("WhatsApp is not configured.")
    url = f"https://graph.facebook.com/v21.0/{settings.whatsapp_phone_id.strip()}/messages"
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            url,
            headers={"Authorization": f"Bearer {settings.whatsapp_token.strip()}"},
            json={
                "messaging_product": "whatsapp",
                "to": address,
                "type": "text",
                "text": {"body": body[:4000]},
            },
        )
        response.raise_for_status()


async def send_telegram(settings: Settings, chat_id: str, body: str) -> None:
    address = (chat_id or "").strip()
    if not address or not settings.telegram_bot_token.strip():
        raise ChannelNotConfigured("Telegram is not configured.")
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token.strip()}/sendMessage"
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(url, json={"chat_id": address, "text": body[:4000]})
        response.raise_for_status()
