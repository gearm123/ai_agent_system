"""The email that tells an invited person where to sign in."""

from __future__ import annotations

import logging
from html import escape

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies import load_company, overlay
from app.config import Settings
from app.db.models import Customer, CustomerConfig, Widget
from app.queue.jobs import enqueue_signin_email
from app.staff.branding import branding_payload
from app.staff.login import INVITE_DAYS

logger = logging.getLogger(__name__)

TEXTS = {
    "en": {
        "subject": "You've been invited to {company} on {app}",
        "button": "Sign in",
        "note": "This link expires in {days} days and works once.",
    },
    "he": {
        "subject": "הוזמנתם להצטרף אל {company} ב-{app}",
        "button": "התחברות",
        "note": "הקישור תקף למשך {days} ימים ולשימוש חד-פעמי.",
    },
}


async def _language(session: AsyncSession, company_id: str) -> str:
    """The company's language is the one its newest active website chat speaks."""
    found = await session.scalar(
        select(Widget.language)
        .where(Widget.company_id == company_id, Widget.active.is_(True))
        .order_by(Widget.created_at.desc())
        .limit(1)
    )
    return "he" if (found or "").lower().startswith("he") else "en"


def invite_message(language: str, company: str, app: str, link: str, color: str) -> tuple[str, str, str]:
    """Subject, plain text, and HTML with a sign-in button."""
    texts = TEXTS[language]
    subject = " ".join(texts["subject"].format(company=company, app=app).split())
    note = texts["note"].format(days=INVITE_DAYS)
    plain = f"{subject}\n\n{texts['button']}:\n{link}\n\n{note}"
    direction = "rtl" if language == "he" else "ltr"
    html = (
        f'<!doctype html><html lang="{language}" dir="{direction}"><body style="font-family:sans-serif">'
        f"<p>{escape(subject)}</p>"
        f'<p><a href="{escape(link)}" style="display:inline-block;padding:12px 24px;border-radius:6px;'
        f'background:{escape(color)};color:#ffffff;text-decoration:none">{texts["button"]}</a></p>'
        f"<p>{escape(note)}</p></body></html>"
    )
    return subject, plain, html


async def queue_invite_email(
    session: AsyncSession, settings: Settings, *, company_id: str, to: str, link: str
) -> None:
    """Queue the invitation, through the company's SMTP when it has one. Without SMTP it is only logged."""
    sender_id = None
    if overlay(settings, await load_company(session, settings, company_id)).smtp_configured:
        sender_id = company_id
    elif not settings.smtp_configured:
        logger.warning("An invitation email was not sent: email is not configured.")
        return
    company = await session.get(Customer, company_id)
    config = await session.get(CustomerConfig, company_id)
    branding = branding_payload(company, config, settings)
    app = branding["name"] if branding["name"] != company.name else settings.app_name
    subject, plain, html = invite_message(
        await _language(session, company_id), company.name, app, link, branding["colors"]["primary"]
    )
    await enqueue_signin_email(
        session, settings, to=to, subject=subject, body=plain, html=html, company_id=sender_id
    )
