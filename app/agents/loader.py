"""Turn the agent configuration dicts into the objects the runner uses.

The dict is model, instructions, tools, and data_sources. The runner adds the five basic tools for each data source. Folder limits, delegation targets, and the customer-support scope stay here because the tools enforce them. They are not sent to Gemini.
"""

from __future__ import annotations

from app.agents.configurations import AGENT_CONFIGS
from app.core.registry import Registry
from app.core.types import AgentConfig, AgentPermissions
from app.knowledge.access import DATA_SOURCES

_DISPLAY = {
    "office-assistant": (
        "Office assistant",
        "Answers staff questions about orders, customers, and documents, and delegates specialist work.",
    ),
    "knowledge-base": (
        "Knowledge base",
        "Answers from procedures, manuals, and policies in Drive and cites the file names.",
    ),
    "executive-briefing": (
        "Executive briefing",
        "Prepares a daily or weekly management summary of sales, overdue payments, open purchase orders, and pending approvals.",
    ),
    "email-triage": (
        "Email triage",
        "Reads the shared inbox, classifies messages, summarizes them, drafts replies, and routes invoices to the invoice clerk.",
    ),
    "invoice-clerk": (
        "Invoice clerk",
        "Reads supplier invoices, extracts fields, matches them to purchase orders, and flags mismatches.",
    ),
    "collections": (
        "Collections",
        "Finds overdue customer invoices, drafts reminders by stage, and escalates long-overdue cases.",
    ),
    "procurement-quotes": (
        "Procurement quotes",
        "Compares supplier quotes on price, lead time, and terms, then recommends one with reasons.",
    ),
    "sales-quote-drafter": (
        "Sales quote drafter",
        "Turns a customer request into a draft quote using that customer's order history.",
    ),
    "customer-support": (
        "Customer support",
        "Answers one identified customer about their own orders, deliveries, and invoices.",
    ),
    "contract-assistant": (
        "Contract assistant",
        "Summarizes contracts, extracts dates and terms, flags unusual clauses, and creates renewal reminders.",
    ),
}

_LIMITS: dict[str, tuple[int, AgentPermissions]] = {
    "office-assistant": (
        8,
        AgentPermissions(
            drive_folders=["Knowledge", "Drafts", "Invoices", "Quotes", "Contracts"],
            delegate_agents=[
                "knowledge-base",
                "invoice-clerk",
                "collections",
                "procurement-quotes",
                "sales-quote-drafter",
                "contract-assistant",
                "email-triage",
                "executive-briefing",
                "customer-support",
            ],
        ),
    ),
    "knowledge-base": (6, AgentPermissions(drive_folders=["Knowledge"])),
    "executive-briefing": (8, AgentPermissions(drive_folders=["Drafts"])),
    "email-triage": (
        8,
        AgentPermissions(delegate_agents=["invoice-clerk", "customer-support", "collections"]),
    ),
    "invoice-clerk": (8, AgentPermissions(drive_folders=["Invoices", "Drafts"])),
    "collections": (8, AgentPermissions()),
    "procurement-quotes": (8, AgentPermissions(drive_folders=["Quotes", "Drafts"])),
    "sales-quote-drafter": (8, AgentPermissions(drive_folders=["Quotes", "Knowledge", "Drafts"])),
    "customer-support": (6, AgentPermissions(enforce_customer_scope=True)),
    "contract-assistant": (8, AgentPermissions(drive_folders=["Contracts", "Drafts"])),
}


def agent_table_rows() -> list[dict]:
    """Rows for the shared agents table. The name is the id used in the API."""
    rows = []
    for name, config in AGENT_CONFIGS.items():
        title, _description = _DISPLAY[name]
        max_steps, _permissions = _LIMITS[name]
        rows.append(
            {
                "name": name,
                "title": title,
                "model": str(config["model"]),
                "instructions": str(config["instructions"]).strip(),
                "tools": list(config["tools"]),
                "data_sources": list(config.get("data_sources") or []),
                "max_steps": max_steps,
            }
        )
    return rows


def load_agents(registry: Registry) -> dict[str, AgentConfig]:
    agents: dict[str, AgentConfig] = {}
    for name, config in AGENT_CONFIGS.items():
        tools = list(config["tools"])
        data_sources = list(config.get("data_sources") or [])
        unknown = [tool for tool in tools if registry.get(tool) is None]
        if unknown:
            raise ValueError(f"Agent '{name}' uses unknown tools: {', '.join(unknown)}")
        unknown_sources = [source for source in data_sources if source not in DATA_SOURCES]
        if unknown_sources:
            raise ValueError(f"Agent '{name}' uses unknown data sources: {', '.join(unknown_sources)}")
        title, description = _DISPLAY[name]
        max_steps, permissions = _LIMITS[name]
        agents[name] = AgentConfig(
            name=name,
            title=title,
            description=description,
            model=str(config["model"]),
            instructions=str(config["instructions"]).strip(),
            tools=tools,
            max_steps=max_steps,
            memory_enabled=True,
            temperature=None,
            permissions=permissions,
            data_sources=data_sources,
        )
    missing = [
        target
        for agent in agents.values()
        for target in agent.permissions.delegate_agents
        if target not in agents
    ]
    if missing:
        raise ValueError("Unknown delegate targets: " + ", ".join(sorted(set(missing))))
    return agents
