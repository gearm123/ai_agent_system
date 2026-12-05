"""Deliver a line of text to the channel a conversation already lives on."""

from __future__ import annotations

from app.channels.adapters import send_email, send_telegram, send_whatsapp
from app.config import Settings
from app.db.models import Conversation
from app.db.repositories import add_message
from sqlalchemy.ext.asyncio import AsyncSession


async def push_external(conversation: Conversation, text: str, *, settings: Settings) -> None:
    """Send to WhatsApp, Telegram, or email. Web threads have no external push."""
    channel = (conversation.channel or "web").strip() or "web"
    if channel == "web":
        return
    body = text.strip()
    address = (conversation.channel_address or "").strip()
    if channel == "whatsapp":
        await send_whatsapp(settings, address, body)
    elif channel == "telegram":
        own = settings.model_copy(update={"telegram_bot_token": settings.company_telegram_bot_token})
        await send_telegram(own, address, body)
    elif channel == "email":
        await send_email(settings, address, body, {"subject": conversation.title or "Message"})
    else:
        raise RuntimeError(f"This conversation's channel '{channel}' is not supported.")


async def send_to_conversation(
    conversation: Conversation, text: str, *, session: AsyncSession, settings: Settings, approval: dict | None = None
) -> dict:
    """Write the text where this conversation lives, and keep a copy in the thread."""
    channel = (conversation.channel or "web").strip() or "web"
    body = text.strip()
    await push_external(conversation, body, settings=settings)
    await add_message(
        session,
        conversation_id=conversation.id,
        run_id=None,
        role="user",
        type="event",
        content={"text": body, **({"approval": approval} if approval else {})},
    )
    return {"channel": channel, "status": "sent", "conversation_id": conversation.id}
