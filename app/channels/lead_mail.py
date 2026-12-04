"""Which SMTP sends a company's lead and handoff emails: its own, otherwise the platform's."""

from __future__ import annotations

from email.headerregistry import Address
from email.utils import parseaddr

from app.config import Settings


def lead_mail_settings(settings: Settings) -> Settings | None:
    """Settings to send with, or None when neither the company nor the platform has SMTP."""
    if settings.smtp_configured:
        return settings
    server = settings.server
    if not server.smtp_configured:
        return None
    address = parseaddr(server.smtp_from)[1] or server.smtp_from.strip()
    name = " ".join(settings.company_name.split())
    local, _, domain = address.rpartition("@")
    sender = str(Address(display_name=name, username=local, domain=domain)) if name and local else address
    return settings.model_copy(update={
        "smtp_host": server.smtp_host,
        "smtp_port": server.smtp_port,
        "smtp_user": server.smtp_user,
        "smtp_password": server.smtp_password,
        "smtp_from": sender,
        "smtp_reply_to": settings.company_contact_email,
    })
