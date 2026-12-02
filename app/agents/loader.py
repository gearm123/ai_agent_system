"""Turn the agent configuration dicts into the objects the runner uses.

The dict is model, instructions, tools, and data_sources. The runner adds the five basic tools for each data source. Folder limits, delegation targets, and the customer-support scope stay here because the tools enforce them. They are not sent to Gemini.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from app.agents.configurations import AGENT_CONFIGS
from app.core.registry import Registry
from app.core.types import AgentConfig, AgentPermissions
from app.knowledge.access import DATA_SOURCES

_ORCHESTRATOR_FILE = Path(__file__).resolve().parents[2] / "agents" / "definitions" / "orchestrator.yaml"

# Enabled only when someone chooses them: never part of "all agents", and the orchestrator does not delegate to them.
OPT_IN_AGENTS = ("dating-coach",)

_DISPLAY = {
    "office-assistant": (
        "Office assistant",
        "Answers staff questions about orders, customers, documents, uploads, and calendars.",
    ),
    "orchestrator": (
        "Orchestrator",
        "Decides which specialists are needed, delegates each task, and combines their answers.",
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
    "website-assistant": (
        "Website assistant",
        "Answers website visitors from the company's website and hands off to a person when needed.",
    ),
    "admin-assistant": (
        "Admin assistant",
        "Helps a company's admins work with their own system's records through the company API, and answers from the company's website.",
    ),
    "dating-coach": (
        "Dating coach",
        "Personal helper for dating apps: understands conversations, follows the user's own guidelines and style, "
        "keeps a card per match, suggests replies the user sends themselves, and flags when it's the user's move.",
    ),
    "contract-assistant": (
        "Contract assistant",
        "Summarizes contracts, extracts dates and terms, flags unusual clauses, and creates renewal reminders.",
    ),
}

_LIMITS: dict[str, tuple[int, AgentPermissions]] = {
    "office-assistant": (
        8,
        AgentPermissions(drive_folders=["Knowledge", "Drafts", "Invoices", "Quotes", "Contracts"]),
    ),
    "knowledge-base": (6, AgentPermissions(drive_folders=["Knowledge"])),
    "executive-briefing": (8, AgentPermissions(drive_folders=["Drafts"])),
    "email-triage": (8, AgentPermissions()),
    "invoice-clerk": (8, AgentPermissions(drive_folders=["Invoices", "Drafts"])),
    "collections": (8, AgentPermissions()),
    "procurement-quotes": (8, AgentPermissions(drive_folders=["Quotes", "Drafts"])),
    "sales-quote-drafter": (8, AgentPermissions(drive_folders=["Quotes", "Knowledge", "Drafts"])),
    "customer-support": (6, AgentPermissions(enforce_customer_scope=True)),
    "contract-assistant": (8, AgentPermissions(drive_folders=["Contracts", "Drafts"])),
    "website-assistant": (6, AgentPermissions()),
    "admin-assistant": (8, AgentPermissions()),
    "dating-coach": (6, AgentPermissions()),
}


def _configs() -> dict[str, dict]:
    """Python agent dicts plus the orchestrator file."""
    configs = dict(AGENT_CONFIGS)
    raw = yaml.safe_load(_ORCHESTRATOR_FILE.read_text(encoding="utf-8"))
    configs["orchestrator"] = {
        "model": str(raw["model"]),
        "instructions": str(raw["instructions"]),
        "tools": list(raw["tools"]),
        "data_sources": list(raw.get("sources") or []),
        "max_steps": int(raw["max_steps"]),
    }
    return configs


def _limits(name: str, config: dict) -> tuple[int, AgentPermissions]:
    if name == "orchestrator":
        delegates = [target for target in AGENT_CONFIGS if target not in OPT_IN_AGENTS]
        return int(config["max_steps"]), AgentPermissions(delegate_agents=delegates)
    return _LIMITS[name]


def agent_table_rows() -> list[dict]:
    """Rows for the shared agents table. The name is the id used in the API."""
    rows = []
    for name, config in _configs().items():
        title, _description = _DISPLAY[name]
        max_steps, _permissions = _limits(name, config)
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
    for name, config in _configs().items():
        tools = list(config["tools"])
        data_sources = list(config.get("data_sources") or [])
        unknown = [tool for tool in tools if registry.get(tool) is None]
        if unknown:
            raise ValueError(f"Agent '{name}' uses unknown tools: {', '.join(unknown)}")
        unknown_sources = [source for source in data_sources if source not in DATA_SOURCES]
        if unknown_sources:
            raise ValueError(f"Agent '{name}' uses unknown data sources: {', '.join(unknown_sources)}")
        title, description = _DISPLAY[name]
        max_steps, permissions = _limits(name, config)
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
