"""Company branding for a hostname, and the default branding on our own domain."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Customer, CustomerConfig


def host_name(value: str) -> str:
    text = (value or "").strip().lower()
    if "://" in text:
        text = text.split("://", 1)[1]
    text = text.split("/", 1)[0]
    return text.split(":", 1)[0]


async def company_for_host(session: AsyncSession, host: str) -> tuple[Customer, CustomerConfig] | None:
    name = host_name(host)
    if not name or name in {"localhost", "127.0.0.1"}:
        return None
    result = await session.execute(select(CustomerConfig))
    for row in result.scalars():
        domains = {host_name(str(item)) for item in (row.custom_domains or [])}
        if name in domains:
            company = await session.get(Customer, row.customer_id)
            if company is not None:
                return company, row
    return None


def branding_payload(company: Customer | None, config: CustomerConfig | None, settings) -> dict:
    branding = (config.branding if config else None) or {}
    colors = branding.get("colors") if isinstance(branding.get("colors"), dict) else {}
    name = branding.get("name") or (company.name if company else settings.company_name)
    return {
        "company_id": company.id if company else "",
        "name": name,
        "logo": branding.get("logo") or "",
        "colors": {
            "primary": colors.get("primary") or "#1f6b4a",
            "background": colors.get("background") or "#f6f4ef",
            "text": colors.get("text") or "#1c2430",
        },
        "custom_domain": bool(company),
    }
