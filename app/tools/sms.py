"""send_sms: staff agents text one number through the company's Twilio connection.

The runner offers it only to a live staff run, and only when the company has a connection. Nothing undoes a text,
so it waits for approval unless a company write rule says auto.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select

from app.channels import twilio
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.db.models import ChangeRecord, utcnow

NAME = "send_sms"
SENDS_PER_HOUR = 20
BAD_NUMBER = "Give one phone number in international form, such as +972501234567."
LIMIT_REACHED = f"The company's limit of {SENDS_PER_HOUR} SMS sends per hour is reached. Try again later."


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name=NAME,
        description=(
            "Send an SMS text to one phone number from the company's number. Depending on the company's write rules "
            "it waits for human approval, is sent now, or is refused. The result says which."
        ),
        parameters={
            "type": "object",
            "properties": {
                "to": {"type": "string", "description": "The phone number, in international form: +972501234567."},
                "message": {"type": "string", "description": "Short plain text, no markdown."},
            },
            "required": ["to", "message"],
        },
        implementation=send_sms,
        side_effect=True,
    ))


async def refusal(ctx: ToolContext, args: dict) -> str | None:
    """Why this text could not be sent now."""
    from app.channels import sms_chat

    number = twilio.phone_number(args.get("to", ""))
    if not number:
        return BAD_NUMBER
    if not sms_chat.plain_text(str(args.get("message") or "")):
        return "The message is empty."
    if await sms_chat.connection_for(ctx.session, ctx.customer_id) is None:
        return sms_chat.NOT_CONNECTED
    if await sms_chat.opted_out(ctx.session, ctx.customer_id, number):
        return sms_chat.OPTED_OUT
    sent = await ctx.session.scalar(
        select(func.count()).select_from(ChangeRecord).where(
            ChangeRecord.company_id == ctx.customer_id,
            ChangeRecord.tool == NAME,
            ChangeRecord.created_at > utcnow() - timedelta(hours=1),
        )
    )
    return LIMIT_REACHED if sent >= SENDS_PER_HOUR else None


async def send_sms(ctx: ToolContext, to: str, message: str) -> dict:
    from app.channels import sms_chat

    refused = await refusal(ctx, {"to": to, "message": message})
    if refused:
        return {"error": refused}
    number = twilio.phone_number(to)
    try:
        ids = await sms_chat.send_sms(ctx.session, ctx.settings, ctx.customer_id, number, message)
    except RuntimeError as exc:
        return {"error": str(exc)}
    return {"sent": True, "to": number, "message_ids": ids}
