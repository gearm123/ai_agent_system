"""Two companies, with different files, so isolation is the default."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CustomerConfig, SourceItem, User, UserSource, utcnow
from app.db.repositories import save_customer, sync_agents

AGENTS = [
    "office-assistant",
    "knowledge-base",
    "executive-briefing",
    "email-triage",
    "invoice-clerk",
    "collections",
    "procurement-quotes",
    "sales-quote-drafter",
    "customer-support",
    "contract-assistant",
    "orchestrator",
]
SOURCES = ["drive", "uploads", "email", "website", "gmail", "google_calendar", "outlook_mail", "outlook_calendar"]


async def seed_companies(session: AsyncSession) -> None:
    await sync_agents(session)
    await save_customer(session, customer_id="acme_test", name="Acme Test", agents=AGENTS, sources=SOURCES)
    await save_customer(session, customer_id="beta_test", name="Beta Test", agents=AGENTS, sources=["uploads"])
    session.add(CustomerConfig(customer_id="acme_test", description="Acme makes valves", timezone="Asia/Jerusalem", drive_folders_json='{"Invoices":"folder-invoices","Quotes":"folder-quotes","Contracts":"folder-contracts","Knowledge":"folder-knowledge","Drafts":"folder-drafts"}'))
    session.add(CustomerConfig(customer_id="beta_test", description="Beta is a different plant", timezone="Asia/Jerusalem"))
    session.add(User(id="dana", customer_id="acme_test", name="Dana", role="manager", email="dana@acme.test", allowed_agents=[], active=True))
    session.add(User(id="support-acme", customer_id="acme_test", name="Noa", role="support", email="noa@acme.test", allowed_agents=[], active=True))
    session.add(User(id="beta-user", customer_id="beta_test", name="Boaz", role="manager", email="boaz@beta.test", allowed_agents=[], active=True))
    await session.commit()


async def add_catalog_item(
    session: AsyncSession,
    *,
    customer_id: str,
    source: str,
    item_id: str,
    name: str,
    path: str,
    summary: str,
    doc_type: str = "other",
    entities: dict | None = None,
    key_dates: dict | None = None,
    owner_id: str | None = None,
) -> None:
    session.add(
        SourceItem(
            customer_id=customer_id,
            source=source,
            item_id=item_id,
            name=name,
            path=path,
            summary=summary,
            doc_type=doc_type,
            entities=entities or {},
            key_dates=key_dates or {},
            owner_id=owner_id,
            updated_at=utcnow(),
        )
    )
    await session.commit()


async def grant_source(session: AsyncSession, user_id: str, source: str) -> None:
    session.add(UserSource(user_id=user_id, source=source))
    await session.commit()
