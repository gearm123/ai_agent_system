"""Deliver a line of text to the channel a conversation already lives on."""

from __future__ import annotations

from app.channels.adapters import send_email, send_telegram
from app.config import Settings
from app.db.models import Conversation, WhatsAppNumber
from app.db.repositories import add_message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def shared_with_phone(session: AsyncSession, company_id: str) -> bool:
    """Whether the company's WhatsApp number is also used in the WhatsApp Business app."""
    found = select(WhatsAppNumber.id).where(WhatsAppNumber.company_id == company_id, WhatsAppNumber.coexistence.is_(True))
    return await session.scalar(found) is not None


async def push_external(conversation: Conversation, text: str, *, session: AsyncSession, settings: Settings) -> None:
    """Send to a chat app or email. Web threads have no external push."""
    channel = (conversation.channel or "web").strip() or "web"
    if channel == "web":
        return
    body = text.strip()
    address = (conversation.channel_address or "").strip()
    if channel in ("whatsapp", "messenger", "instagram"):
        from app.channels.windowed import send_to_customer  # imports the runner, which imports this package

        if channel == "whatsapp" and await shared_with_phone(session, conversation.customer_id):
            # Reminders and later follow-ups: on such a number the agent only answers an incoming message.
            raise RuntimeError("Nothing is sent unprompted on a number shared with the WhatsApp Business app.")
        await send_to_customer(session, settings, conversation, body)
    elif channel == "sms":
        from app.channels import sms_chat  # imports the runner, which imports this package

        await sms_chat.send_to_customer(session, settings, conversation, body)
    elif channel == "line":
        from app.channels import line_chat  # imports the runner, which imports this package

        await line_chat.send_to_customer(session, settings, conversation, body)
    elif channel == "telegram":
        own = settings.model_copy(update={"telegram_bot_token": settings.company_telegram_bot_token})
        await send_telegram(own, address, body)
    elif channel == "slack":
        from app.channels.slack_chat import send_to_thread  # imports the runner, which imports this package

        await send_to_thread(session, settings, conversation, body)
    elif channel == "teams":
        from app.channels import teams_chat

        await teams_chat.send_to_thread(session, settings, conversation, body)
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
    carded = False
    if channel == "slack" and approval:
        from app.channels.slack_cards import card_for

        carded = await card_for(session, str(approval.get("id") or "")) is not None  # the card shows it
    if channel == "teams" and approval:
        from app.channels import teams_cards

        carded = await teams_cards.card_for(session, str(approval.get("id") or "")) is not None
    if not carded:
        await push_external(conversation, body, session=session, settings=settings)
    await add_message(
        session,
        conversation_id=conversation.id,
        run_id=None,
        role="user",
        type="event",
        content={"text": body, **({"approval": approval} if approval else {})},
    )
    return {"channel": channel, "status": "sent", "conversation_id": conversation.id}
