"""Outbound channel adapters. An unconfigured channel records a failure and does not raise a network call."""

from __future__ import annotations

import asyncio

from app.channels import telegram, whatsapp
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
    """Notifications go from the company's own number, or from the server's when the company has none."""
    address = (to or "").strip()
    token, phone_id = settings.company_whatsapp_token.strip(), settings.company_whatsapp_phone_id.strip()
    if not token or not phone_id:
        token, phone_id = settings.whatsapp_token.strip(), settings.whatsapp_phone_id.strip()
    if not address or not token or not phone_id:
        raise ChannelNotConfigured("WhatsApp is not configured.")
    await whatsapp.send_text(token, phone_id, address, body)


async def send_telegram(settings: Settings, chat_id: str, body: str) -> None:
    address = (chat_id or "").strip()
    if not address or not settings.telegram_bot_token.strip():
        raise ChannelNotConfigured("Telegram is not configured.")
    await telegram.send_text(settings.telegram_bot_token.strip(), address, body)
