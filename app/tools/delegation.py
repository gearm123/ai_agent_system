"""Ask one specialist to answer a task. A specialist cannot delegate further."""

from __future__ import annotations

import asyncio
import weakref
from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.db.models import Conversation, User
from app.db.repositories import customer_agent_names

DELEGATION_TIMEOUT = 90
PARALLEL_LIMIT = 3
_sqlite_gate = asyncio.Lock()
# Weak values: a lock lives only while someone holds or awaits it.
_pair_locks: weakref.WeakValueDictionary[tuple[str, str], asyncio.Lock] = weakref.WeakValueDictionary()


def register(registry: Registry) -> None:
    registry.register(_declaration("Ask another agent to handle one specialist task and return its answer.", []))


def _declaration(description: str, names: list[str]) -> ToolSpec:
    agent_name: dict = {"type": "string", "description": "Specialist to call."}
    if names:
        agent_name["enum"] = names
    return ToolSpec(
        name="delegate_to_agent",
        description=description,
        parameters={
            "type": "object",
            "properties": {
                "agent_name": agent_name,
                "task": {
                    "type": "string",
                    "description": (
                        "The user's request in the user's own words, plus context they already gave. "
                        "Do not add filters, senders, recipients, or constraints they did not ask for."
                    ),
                },
            },
            "required": ["agent_name", "task"],
        },
        implementation=delegate_to_agent,
        timeout=DELEGATION_TIMEOUT + 10,
    )


def _description(agents: dict, names: list[str]) -> str:
    if not names:
        return "No specialist is available for this user. Do not invent an answer."
    lines = [f"- {name}: {capability_line(agents[name])}" for name in names]
    return "Ask one specialist to handle a self-contained task and return its answer.\n" + "\n".join(lines)


_MAIL_SOURCES = ("email", "gmail", "outlook_mail")
_CALENDAR_SOURCES = {"google_calendar", "outlook_calendar"}
_RECORD_GROUPS = (
    ("orders", {"get_order", "search_orders"}),
    ("customers", {"get_customer", "search_customers"}),
    ("invoices", {"get_open_invoices"}),
    ("purchase orders", {"search_purchase_orders", "get_purchase_order"}),
    ("the business summary", {"get_business_summary"}),
)
_EXTRACTS = (
    ("extract_invoice_fields", "invoice fields"),
    ("extract_quote_fields", "quote fields"),
    ("extract_contract_terms", "contract terms"),
)


def capability_line(agent) -> str:
    """One line of what this specialist can do, from its tools and sources."""
    tools = set(agent.tools or [])
    sources = list(agent.data_sources or [])
    clauses: list[str] = []
    access = _access_clause(sources)
    if access:
        clauses.append(access)
    records = [label for label, names in _RECORD_GROUPS if tools & names]
    if records:
        clauses.append("look up " + _join(records))
    extracts = [label for name, label in _EXTRACTS if name in tools]
    if extracts:
        clauses.append("extract " + _join(extracts))
    if "email_draft_reply" in tools and "email_send" in tools:
        clauses.append("draft and send emails (sending needs approval)")
    elif "email_send" in tools:
        clauses.append("send emails (sending needs approval)")
    elif "email_draft_reply" in tools:
        clauses.append("draft emails")
    if "drive_create_draft_document" in tools:
        clauses.append("create draft documents (needs approval)")
    if "drive_upload_file" in tools:
        clauses.append("upload Drive files (needs approval)")
    if "drive_move_file" in tools:
        clauses.append("move Drive files (needs approval)")
    if "request_approval" in tools:
        clauses.append("request approval for a recorded action")
    if "calculate" in tools:
        clauses.append("calculate")
    if "create_reminder" in tools and "list_reminders" in tools:
        clauses.append("set and list reminders")
    elif "create_reminder" in tools:
        clauses.append("set reminders")
    elif "list_reminders" in tools:
        clauses.append("list reminders")
    if "save_note" in tools and "search_notes" in tools:
        clauses.append("save and search notes")
    elif "save_note" in tools:
        clauses.append("save notes")
    elif "search_notes" in tools:
        clauses.append("search notes")
    if any(source in sources for source in _MAIL_SOURCES) and "email_send" not in tools:
        clauses.append("cannot send email")
    return "; ".join(clauses) + "."


def _access_clause(sources: list[str]) -> str:
    if sources and all(source in _MAIL_SOURCES for source in sources):
        return "read, search and summarize email"
    labels = _source_labels(sources)
    if not labels:
        return ""
    return "search and read " + _join(labels)


def _source_labels(sources: list[str]) -> list[str]:
    have = set(sources)
    labels: list[str] = []
    if "drive" in have:
        labels.append("Drive")
    if "uploads" in have:
        labels.append("uploads")
    if "website" in have:
        labels.append("the website")
    mail = [label for key, label in (("email", "email"), ("gmail", "Gmail"), ("outlook_mail", "Outlook mail")) if key in have]
    if len(mail) > 1 or "email" in have:
        labels.append("email")
    else:
        labels.extend(mail)
    if have & _CALENDAR_SOURCES:
        labels.append("Calendar")
    return labels


def _join(items: list[str]) -> str:
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + " and " + items[-1]


async def specialist_names(
    session: AsyncSession,
    *,
    customer_id: str,
    user_id: str | None,
    agents: dict,
) -> list[str]:
    """Specialists this company enabled and this user may call. An empty user list adds no extra limit."""
    enabled = set(await customer_agent_names(session, customer_id) or [])
    granted: list[str] = []
    if user_id:
        user = await session.get(User, user_id)
        if user is not None:
            granted = [str(name) for name in (user.allowed_agents or [])]
    chosen = []
    for name in agents:
        if name == "orchestrator" or name not in enabled:
            continue
        if granted and name not in granted:
            continue
        chosen.append(name)
    return chosen


async def prepare_delegate_declarations(
    session: AsyncSession,
    declarations: list[ToolSpec],
    *,
    customer_id: str,
    user_id: str | None,
    agents: dict,
) -> list[ToolSpec]:
    if not any(spec.name == "delegate_to_agent" for spec in declarations):
        return declarations
    names = await specialist_names(session, customer_id=customer_id, user_id=user_id, agents=agents)
    bound = _declaration(_description(agents, names), names)
    return [bound if spec.name == "delegate_to_agent" else spec for spec in declarations]


def _pair_lock(parent_id: str, agent_name: str) -> asyncio.Lock:
    key = (parent_id, agent_name)
    lock = _pair_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _pair_locks[key] = lock
    return lock


def _refused(agent_name: str, message: str) -> dict:
    return {
        "agent": agent_name,
        "answer": "",
        "approval_ids": [],
        "status": "error",
        "error": message,
    }


async def delegate_to_agent(ctx: ToolContext, agent_name: str, task: str) -> dict:
    if ctx.delegation_depth >= 1:
        return {"error": "Delegation depth limit reached."}
    try:
        return await asyncio.wait_for(_delegate(ctx, agent_name, task), DELEGATION_TIMEOUT)
    except TimeoutError:
        return {
            "agent": agent_name,
            "answer": "",
            "approval_ids": [],
            "status": "timeout",
        }


async def _delegate(ctx: ToolContext, agent_name: str, task: str) -> dict:
    factory = async_sessionmaker(ctx.session.bind, expire_on_commit=False, class_=AsyncSession)
    if ctx.session.bind.dialect.name == "sqlite":
        async with _sqlite_gate:
            async with factory() as session:
                return await _delegate_in(session, ctx, agent_name, task)
    async with factory() as session:
        return await _delegate_in(session, ctx, agent_name, task)


async def _delegate_in(session: AsyncSession, ctx: ToolContext, agent_name: str, task: str) -> dict:
    allowed = await specialist_names(
        session,
        customer_id=ctx.customer_id,
        user_id=ctx.user_id,
        agents=ctx.agents,
    )
    if agent_name not in allowed or agent_name not in ctx.agents:
        return _refused(agent_name, f"This agent cannot delegate to '{agent_name}'.")
    parent = await session.get(Conversation, ctx.conversation_id)
    if parent is not None and parent.handled_by == "human":
        return {
            "agent": agent_name,
            "answer": "",
            "approval_ids": [],
            "status": "handed_off",
        }
    async with _pair_lock(ctx.conversation_id, agent_name):
        existing = await _child_conversation(
            session,
            parent_id=ctx.conversation_id,
            customer_id=ctx.customer_id,
            user_id=ctx.user_id,
            agent_name=agent_name,
        )
        from app.core.runner import run_agent

        specialist = replace(
            ctx.agents[agent_name],
            tools=[name for name in ctx.agents[agent_name].tools if name != "delegate_to_agent"],
        )
        result = await run_agent(
            session=session,
            agent=specialist,
            settings=ctx.settings,
            registry=ctx.registry,
            gemini=ctx.gemini,
            agents=ctx.agents,
            customer_id=ctx.customer_id,
            conversation_id=existing.id if existing is not None else None,
            user_id=ctx.user_id,
            message=None,
            task=task,
            context=ctx.context,
            trigger="delegation",
            delegation_depth=ctx.delegation_depth + 1,
            parent_run_id=ctx.run_id,
            parent_conversation_id=ctx.conversation_id,
        )
    status = "handed_off" if result.status == "with_human" else result.status
    payload = {
        "agent": agent_name,
        "answer": result.reply,
        "approval_ids": list(result.pending_approvals),
        "status": status,
        "run_id": result.run_id,
    }
    if result.error:
        payload["error"] = result.error
    return payload


async def _child_conversation(
    session: AsyncSession,
    *,
    parent_id: str,
    customer_id: str,
    user_id: str | None,
    agent_name: str,
) -> Conversation | None:
    stmt = select(Conversation).where(
        Conversation.parent_conversation_id == parent_id,
        Conversation.customer_id == customer_id,
        Conversation.agent_name == agent_name,
        Conversation.trigger == "delegation",
    )
    if user_id is None:
        stmt = stmt.where(Conversation.user_id.is_(None))
    else:
        stmt = stmt.where(Conversation.user_id == user_id)
    result = await session.execute(stmt.order_by(Conversation.created_at.asc()))
    return result.scalars().first()
