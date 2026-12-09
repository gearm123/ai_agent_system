"""Save a website visitor who agreed to be contacted."""

from __future__ import annotations

from app.core.leads import capture, clean_email, clean_phone
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="capture_lead",
        description=(
            "Save a visitor who wants to be contacted about the company's products or services, so a person can follow up. "
            "First ask whether they want someone to contact them and ask for their name and a phone number or email. "
            "Set consent to true only after the visitor clearly agreed to be contacted; otherwise the tool refuses. "
            "Never say someone will contact them unless this tool succeeded."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "The visitor's name."},
                "email": {"type": "string", "description": "The visitor's email, if they gave one."},
                "phone": {"type": "string", "description": "The visitor's phone number, if they gave one."},
                "interest": {"type": "string", "description": "What they are interested in, a few words."},
                "summary": {"type": "string", "description": "One or two sentences on what they asked."},
                "consent": {"type": "boolean", "description": "True only if the visitor agreed to be contacted."},
            },
            "required": ["name", "interest", "summary", "consent"],
        },
        implementation=capture_lead,
    ))


async def capture_lead(
    ctx: ToolContext,
    name: str,
    interest: str,
    summary: str,
    consent: bool = False,
    email: str = "",
    phone: str = "",
) -> dict:
    if consent is not True:
        return {"error": "The visitor has not agreed to be contacted. Ask them first, and call this again with consent true only if they agree."}
    name = (name or "").strip()
    good_email, good_phone = clean_email(email), clean_phone(phone)
    if not name:
        return {"error": "Ask the visitor for their name."}
    if not good_email and not good_phone:
        return {"error": "Ask the visitor for a valid email address or phone number, then call this again."}
    return await capture(
        ctx,
        name=name[:200],
        email=good_email,
        phone=good_phone,
        interest=(interest or "").strip()[:300],
        summary=(summary or "").strip()[:1000],
    )
