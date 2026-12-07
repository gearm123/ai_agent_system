"""Which sources an agent may use on a given run, and the tools that follow from that."""

from __future__ import annotations

from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.registry import Registry, ToolSpec
from app.core.types import AgentConfig
from app.db.models import CustomerSource, KnowledgeChunk, UserSource
from app.knowledge.basic_schema import (
    OPERATIONS,
    describe_parameters,
    operation_of,
    parameters,
    source_of,
    tool_name,
)

DATA_SOURCES = (
    "drive",
    "email",
    "website",
    "uploads",
    "gmail",
    "google_calendar",
    "outlook_mail",
    "outlook_calendar",
    "onedrive",
    "company_records",
)

# Listed on the Sources page as "Not set up" and nowhere else: no tools, no sync, never enabled.
# They move into DATA_SOURCES when their step is built.
PLANNED_SOURCES: tuple[str, ...] = ()

SOURCE_LABELS = {
    "onedrive": "OneDrive and SharePoint",
    "excel": "Excel workbooks",
    "drive": "Google Drive",
    "email": "Email",
    "website": "Website",
    "uploads": "Uploads",
    "gmail": "Gmail",
    "google_calendar": "Google Calendar",
    "outlook_mail": "Outlook mail",
    "outlook_calendar": "Outlook calendar",
    "company_records": "Company records",
}


RECORD_TOOLS = {
    "get_order",
    "search_orders",
    "get_customer",
    "search_customers",
    "search_purchase_orders",
    "get_purchase_order",
    "get_open_invoices",
    "get_business_summary",
}


def records_enabled(settings) -> bool:
    """Mock is the demo. A real company needs mode live and a base URL."""
    mode = str(getattr(settings, "company_api_mode", "") or "").strip().lower()
    if mode == "mock":
        return not getattr(settings, "company_api_dataset", "")  # the record tools read the default demo
    return mode == "live" and bool(str(getattr(settings, "company_api_base_url", "") or "").strip())


def visible_tools(agent: AgentConfig, sources: list[str], *, records: bool = True) -> list[str]:
    """Action tools from the config, plus the five basic tools for each allowed source."""
    generated = {tool_name(operation, source) for operation in OPERATIONS for source in DATA_SOURCES}
    names = [name for name in agent.tools if name not in generated]
    if not records:
        names = [name for name in names if name not in RECORD_TOOLS]
    for source in sources:
        for operation in OPERATIONS:
            names.append(tool_name(operation, source))
    if sources and "describe_source" not in names:
        names.append("describe_source")
    return names


async def sources_with_embeddings(session: AsyncSession, customer_id: str, sources: list[str]) -> set[str]:
    """Sources that already have embedded chunks. Meaning search is declared only for these."""
    if not sources:
        return set()
    rows = await session.execute(
        select(KnowledgeChunk.source)
        .where(KnowledgeChunk.customer_id == customer_id, KnowledgeChunk.source.in_(list(sources)))
        .distinct()
    )
    return set(rows.scalars().all())


def without_unindexed_knowledge(names: list[str], embedded: set[str]) -> list[str]:
    """Drop search_knowledge for a source that has no embeddings."""
    kept = []
    for name in names:
        if operation_of(name) == "search_knowledge" and source_of(name) not in embedded:
            continue
        kept.append(name)
    return kept


def declarations_for(registry: Registry, names: list[str], sources: list[str]) -> list[ToolSpec]:
    """Fill each source enum with only the sources this agent may use."""
    allowed = list(sources)
    specs: list[ToolSpec] = []
    for name in names:
        spec = registry.get(name)
        if spec is None:
            continue
        if name == "describe_source":
            if not allowed:
                continue
            specs.append(replace(spec, parameters=describe_parameters(allowed)))
            continue
        operation = operation_of(name)
        bound = source_of(name)
        if operation and bound:
            if bound not in allowed:
                continue
            spec = replace(spec, parameters=parameters(operation, [bound]))
        specs.append(spec)
    return specs


async def effective_sources(
    session: AsyncSession,
    *,
    customer_id: str,
    user_id: str | None,
    agent: AgentConfig,
) -> list[str]:
    """Company sources, narrowed by the agent config and by a user's own grants."""
    company_rows = await session.execute(
        select(CustomerSource.source).where(CustomerSource.customer_id == customer_id)
    )
    company = set(company_rows.scalars().all())
    allowed = [source for source in agent.data_sources if source in company]
    if not user_id:
        return allowed
    user_rows = await session.execute(select(UserSource.source).where(UserSource.user_id == user_id))
    granted = list(user_rows.scalars().all())
    if not granted:
        return allowed
    return [source for source in allowed if source in granted]
