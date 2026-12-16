"""Register every built-in tool."""

from __future__ import annotations

from app.core.registry import Registry
from app.tools import (
    approvals_tools,
    company_api,
    delegation,
    draft_tools,
    drive,
    email_tools,
    excel,
    extraction,
    handoff,
    leads,
    memory_tools,
    google_write,
    outlook_write,
    reminders,
    sms,
    source_access,
    utilities,
    web,
    word,
)


def register_all(registry: Registry) -> None:
    utilities.register(registry)
    company_api.register(registry)
    drive.register(registry)
    excel.register(registry)
    word.register(registry)
    extraction.register(registry)
    source_access.register(registry)
    email_tools.register(registry)
    google_write.register(registry)
    outlook_write.register(registry)
    web.register(registry)
    memory_tools.register(registry)
    draft_tools.register(registry)
    approvals_tools.register(registry)
    delegation.register(registry)
    reminders.register(registry)
    handoff.register(registry)
    leads.register(registry)
    sms.register(registry)
