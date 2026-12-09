"""Small data-access helpers. Each write commits so a crash keeps earlier steps."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.loader import agent_table_rows
from app.db.models import (
    Agent,
    AgentRun,
    Approval,
    ChangeRecord,
    Conversation,
    Draft,
    Customer,
    CustomerAgent,
    CustomerConnection,
    CustomerSource,
    GeminiCall,
    MemoryNote,
    Message,
    Reminder,
    RunEvent,
    ToolCallRecord,
    utcnow,
)
from app.knowledge.access import DATA_SOURCES


async def sync_agents(session: AsyncSession) -> None:
    """Write each agent configuration into the shared agents table."""
    for row in agent_table_rows():
        agent = await session.get(Agent, row["name"])
        if agent is None:
            session.add(Agent(**row))
            continue
        agent.title = row["title"]
        agent.model = row["model"]
        agent.instructions = row["instructions"]
        agent.tools = row["tools"]
        agent.data_sources = row["data_sources"]
        agent.max_steps = row["max_steps"]
    await session.commit()


async def customer_agent_names(session: AsyncSession, customer_id: str) -> list[str] | None:
    """Agent names for one company. None means that company does not exist."""
    customer = await session.get(Customer, customer_id)
    if customer is None:
        return None
    result = await session.execute(
        select(CustomerAgent.agent_name).where(CustomerAgent.customer_id == customer_id)
    )
    return list(result.scalars().all())


async def customer_source_names(session: AsyncSession, customer_id: str) -> list[str] | None:
    customer = await session.get(Customer, customer_id)
    if customer is None:
        return None
    result = await session.execute(
        select(CustomerSource.source).where(CustomerSource.customer_id == customer_id)
    )
    return list(result.scalars().all())


async def connection_rows(session: AsyncSession, customer_id: str) -> list[CustomerConnection]:
    result = await session.execute(
        select(CustomerConnection).where(CustomerConnection.customer_id == customer_id)
    )
    return list(result.scalars().all())


async def save_connection(
    session: AsyncSession,
    *,
    customer_id: str,
    platform: str,
    refresh_token: str,
    scopes: str,
    account_email: str | None,
) -> CustomerConnection:
    row = await session.get(CustomerConnection, (customer_id, platform))
    if row is None:
        row = CustomerConnection(
            customer_id=customer_id,
            platform=platform,
            refresh_token=refresh_token,
            scopes=scopes,
            account_email=account_email,
        )
        session.add(row)
    else:
        if refresh_token:
            row.refresh_token = refresh_token
        row.scopes = scopes
        row.account_email = account_email
        row.status = "active"
        row.updated_at = utcnow()
    await session.commit()
    await session.refresh(row)
    return row


WEBSITE_PAGE_LIMIT = 50
WEBSITE_PAGE_LIMIT_MAX = 500


async def website_page_limit(session: AsyncSession, customer_id: str) -> int:
    row = await session.get(CustomerSource, (customer_id, "website"))
    return (row.page_limit if row is not None else None) or WEBSITE_PAGE_LIMIT


async def enable_customer_sources(session: AsyncSession, customer_id: str, sources: list[str]) -> None:
    existing = await session.execute(
        select(CustomerSource.source).where(CustomerSource.customer_id == customer_id)
    )
    already = set(existing.scalars().all())
    added = []
    for source in dict.fromkeys(sources):
        if source not in already:
            session.add(CustomerSource(customer_id=customer_id, source=source))
            added.append(source)
    await session.commit()
    if added:
        from app.knowledge.trigger import request_sync

        await request_sync(session, customer_id, added)


async def save_customer(
    session: AsyncSession,
    *,
    customer_id: str,
    name: str,
    agents: list[str],
    sources: list[str] | None = None,
) -> Customer:
    unknown = []
    for agent_name in agents:
        if await session.get(Agent, agent_name) is None:
            unknown.append(agent_name)
    if unknown:
        raise ValueError("Unknown agents: " + ", ".join(unknown))
    if sources is not None:
        unknown_sources = [source for source in sources if source not in DATA_SOURCES]
        if unknown_sources:
            raise ValueError("Unknown data sources: " + ", ".join(unknown_sources))
    customer = await session.get(Customer, customer_id)
    if customer is None:
        from app.config import get_settings
        from app.core.usage_limit import default_limit, default_model

        customer = Customer(id=customer_id, name=name.strip(), monthly_limit_ils=default_limit(get_settings()), ai_model=default_model(get_settings()))
        session.add(customer)
        await session.flush()
    else:
        customer.name = name.strip()
        await session.execute(delete(CustomerAgent).where(CustomerAgent.customer_id == customer_id))
    for agent_name in dict.fromkeys(agents):
        session.add(CustomerAgent(customer_id=customer_id, agent_name=agent_name))
    existing = await session.execute(
        select(CustomerSource.source).where(CustomerSource.customer_id == customer_id)
    )
    previous = set(existing.scalars().all())
    chosen = sources
    if chosen is not None and "company_records" in previous:
        chosen = [*chosen, "company_records"]  # follows the API catalogs, not the source list
    if chosen is None and not previous:
        chosen = [source for source in DATA_SOURCES if source != "company_records"]  # on once a catalog is saved
    added: list[str] = []
    if chosen is not None:
        # A source that stays keeps its row, and with it its settings.
        await session.execute(
            delete(CustomerSource).where(CustomerSource.customer_id == customer_id, CustomerSource.source.not_in(chosen))
        )
        for source in dict.fromkeys(chosen):
            if source not in previous:
                session.add(CustomerSource(customer_id=customer_id, source=source))
                added.append(source)
    from app.staff.access import ensure_admin_approval_policy

    await ensure_admin_approval_policy(session, customer.id)
    await session.commit()
    await session.refresh(customer)
    if added:
        from app.knowledge.trigger import request_sync

        await request_sync(session, customer_id, added)
    return customer


async def list_customers(session: AsyncSession) -> list[Customer]:
    result = await session.execute(select(Customer).order_by(Customer.name.asc()))
    return list(result.scalars().all())


async def get_conversation(session: AsyncSession, conversation_id: str) -> Conversation | None:
    return await session.get(Conversation, conversation_id)


async def create_conversation(
    session: AsyncSession,
    *,
    customer_id: str,
    agent_name: str,
    user_id: str | None,
    trigger: str,
    title: str | None = None,
    parent_conversation_id: str | None = None,
) -> Conversation:
    conversation = Conversation(
        customer_id=customer_id,
        agent_name=agent_name,
        user_id=user_id,
        trigger=trigger,
        title=title,
        status="open",
        parent_conversation_id=parent_conversation_id,
    )
    session.add(conversation)
    await session.commit()
    await session.refresh(conversation)
    return conversation


async def conversation_family(session: AsyncSession, customer_id: str, roots: list[str]) -> list[str]:
    """A chat plus the delegated threads that hang off it."""
    found = {item for item in roots if item}
    frontier = list(found)
    while frontier:
        result = await session.execute(
            select(Conversation.id).where(
                Conversation.customer_id == customer_id,
                Conversation.parent_conversation_id.in_(frontier),
            )
        )
        frontier = [item for item in result.scalars() if item not in found]
        found.update(frontier)
    return list(found)


async def erase_conversations(session: AsyncSession, ids: list[str]) -> int:
    """Delete chats and the messages, runs, and approvals that belong to them."""
    if not ids:
        return 0
    await session.execute(delete(ChangeRecord).where(ChangeRecord.conversation_id.in_(ids)))
    await session.execute(delete(GeminiCall).where(GeminiCall.conversation_id.in_(ids)))
    await session.execute(delete(ToolCallRecord).where(ToolCallRecord.conversation_id.in_(ids)))
    await session.execute(delete(RunEvent).where(RunEvent.conversation_id.in_(ids)))
    await session.execute(delete(Draft).where(Draft.conversation_id.in_(ids)))
    await session.execute(delete(Message).where(Message.conversation_id.in_(ids)))
    await session.execute(
        delete(Approval).where(
            or_(Approval.conversation_id.in_(ids), Approval.parent_conversation_id.in_(ids))
        )
    )
    await session.execute(update(AgentRun).where(AgentRun.conversation_id.in_(ids)).values(parent_run_id=None))
    await session.execute(delete(AgentRun).where(AgentRun.conversation_id.in_(ids)))
    await session.execute(update(Conversation).where(Conversation.id.in_(ids)).values(parent_conversation_id=None))
    await session.execute(delete(Conversation).where(Conversation.id.in_(ids)))
    await session.commit()
    return len(ids)


async def delete_owned_conversation(
    session: AsyncSession,
    *,
    customer_id: str,
    user_id: str,
    conversation_id: str,
) -> bool:
    conversation = await session.get(Conversation, conversation_id)
    if (
        conversation is None
        or conversation.customer_id != customer_id
        or conversation.user_id != user_id
        or conversation.parent_conversation_id is not None
    ):
        return False
    await erase_conversations(session, await conversation_family(session, customer_id, [conversation.id]))
    return True


async def delete_owned_chats(
    session: AsyncSession,
    *,
    customer_id: str,
    user_id: str,
) -> dict[str, int]:
    """Remove this person's chats and the memory notes the agent uses for the company."""
    result = await session.execute(
        select(Conversation.id).where(
            Conversation.customer_id == customer_id,
            Conversation.user_id == user_id,
            Conversation.parent_conversation_id.is_(None),
        )
    )
    ids = await conversation_family(session, customer_id, list(result.scalars()))
    removed = await erase_conversations(session, ids)
    notes = await session.execute(
        delete(MemoryNote).where(
            MemoryNote.customer_id == customer_id,
            or_(MemoryNote.user_id == user_id, MemoryNote.user_id.is_(None)),
        )
    )
    await session.commit()
    return {"conversations": removed, "notes": notes.rowcount or 0}


async def touch_conversation(session: AsyncSession, conversation: Conversation, title: str | None = None) -> None:
    if title and not conversation.title:
        conversation.title = title[:200]
    conversation.updated_at = utcnow()
    await session.commit()


async def list_conversations(
    session: AsyncSession,
    *,
    customer_id: str,
    agent_name: str,
    user_id: str | None,
    limit: int = 50,
) -> list[Conversation]:
    stmt = select(Conversation).where(
        Conversation.customer_id == customer_id,
        Conversation.agent_name == agent_name,
    )
    if user_id:
        stmt = stmt.where(Conversation.user_id == user_id)
    stmt = stmt.where(Conversation.parent_conversation_id.is_(None))
    stmt = stmt.order_by(Conversation.updated_at.desc()).limit(limit)
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def next_seq(session: AsyncSession, conversation_id: str) -> int:
    result = await session.execute(
        select(func.max(Message.seq)).where(Message.conversation_id == conversation_id)
    )
    current = result.scalar()
    return int(current or 0) + 1


async def add_message(
    session: AsyncSession,
    *,
    conversation_id: str,
    run_id: str | None,
    role: str,
    type: str,
    content: dict,
    author_id: str | None = None,
) -> Message:
    message = Message(
        conversation_id=conversation_id,
        run_id=run_id,
        seq=await next_seq(session, conversation_id),
        role=role,
        type=type,
        content=content,
        author_id=author_id,
    )
    session.add(message)
    conversation = await session.get(Conversation, conversation_id)
    if conversation is not None:
        conversation.updated_at = utcnow()
    await session.commit()
    await session.refresh(message)
    return message


async def list_messages(session: AsyncSession, conversation_id: str) -> list[Message]:
    result = await session.execute(
        select(Message).where(Message.conversation_id == conversation_id).order_by(Message.seq.asc())
    )
    return list(result.scalars().all())


async def list_run_messages(session: AsyncSession, run_id: str) -> list[Message]:
    result = await session.execute(
        select(Message).where(Message.run_id == run_id).order_by(Message.seq.asc())
    )
    return list(result.scalars().all())


async def create_run(
    session: AsyncSession,
    *,
    customer_id: str,
    agent_name: str,
    conversation_id: str,
    trigger: str,
    parent_run_id: str | None = None,
) -> AgentRun:
    run = AgentRun(
        customer_id=customer_id,
        agent_name=agent_name,
        conversation_id=conversation_id,
        trigger=trigger,
        parent_run_id=parent_run_id,
        status="running",
        steps=0,
    )
    session.add(run)
    await session.commit()
    await session.refresh(run)
    return run


async def finish_run(
    session: AsyncSession,
    run: AgentRun,
    *,
    status: str,
    steps: int,
    input_tokens: int | None,
    output_tokens: int | None,
    thinking_tokens: int | None = None,
    cached_tokens: int | None = None,
    call_usage: list | None = None,
    error: str | None = None,
    prompt_snapshot: dict | None = None,
) -> AgentRun:
    run.status = status
    run.steps = steps
    run.input_tokens = input_tokens
    run.output_tokens = output_tokens
    run.thinking_tokens = thinking_tokens
    run.cached_tokens = cached_tokens
    run.call_usage = call_usage
    run.error = error
    if prompt_snapshot is not None:
        run.prompt_snapshot = prompt_snapshot
    from app.core.run_log import apply_call_totals

    await apply_call_totals(session, run)
    run.finished_at = utcnow()
    await session.commit()
    await session.refresh(run)
    return run


async def create_note(
    session: AsyncSession,
    *,
    customer_id: str,
    agent_name: str,
    user_id: str | None,
    content: str,
    source: str,
    created_by: str | None,
    key: str | None = None,
) -> MemoryNote:
    """Add a note. A key this user already used with this agent replaces that note."""
    key = (key or "").strip()[:200] or None
    note = None
    if key:
        found = await session.execute(
            select(MemoryNote).where(
                MemoryNote.customer_id == customer_id,
                MemoryNote.agent_name == agent_name,
                MemoryNote.user_id == user_id,
                func.lower(MemoryNote.key) == key.lower(),
                MemoryNote.active.is_(True),
            )
        )
        note = found.scalars().first()
    if note is None:
        note = MemoryNote(customer_id=customer_id, agent_name=agent_name, user_id=user_id, active=True)
    else:
        note.created_at = utcnow()
    note.key = key
    note.content = content.strip()
    note.source = source
    note.created_by = created_by
    session.add(note)
    await session.commit()
    await session.refresh(note)
    return note


async def list_notes(
    session: AsyncSession,
    *,
    customer_id: str,
    agent_name: str,
    user_id: str | None = None,
    include_inactive: bool = False,
) -> list[MemoryNote]:
    stmt = select(MemoryNote).where(
        MemoryNote.customer_id == customer_id,
        MemoryNote.agent_name == agent_name,
    )
    if not include_inactive:
        stmt = stmt.where(MemoryNote.active.is_(True))
    if user_id is not None:
        stmt = stmt.where((MemoryNote.user_id == user_id) | (MemoryNote.user_id.is_(None)))
    stmt = stmt.order_by(MemoryNote.created_at.desc())
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def update_note(
    session: AsyncSession,
    note_id: str,
    *,
    customer_id: str,
    agent_name: str,
    content: str,
) -> MemoryNote | None:
    note = await session.get(MemoryNote, note_id)
    if note is None or not note.active or note.agent_name != agent_name or note.customer_id != customer_id:
        return None
    note.content = content.strip()
    await session.commit()
    await session.refresh(note)
    return note


async def deactivate_note(session: AsyncSession, note_id: str, *, customer_id: str) -> MemoryNote | None:
    note = await session.get(MemoryNote, note_id)
    if note is None or note.customer_id != customer_id:
        return None
    note.active = False
    await session.commit()
    await session.refresh(note)
    return note


async def create_approval(
    session: AsyncSession,
    *,
    customer_id: str,
    agent_name: str,
    conversation_id: str,
    run_id: str | None,
    action: str,
    payload: dict,
    summary: str,
    parent_conversation_id: str | None = None,
) -> Approval:
    approval = Approval(
        customer_id=customer_id,
        agent_name=agent_name,
        conversation_id=conversation_id,
        parent_conversation_id=parent_conversation_id,
        run_id=run_id,
        action=action,
        payload=payload,
        summary=summary,
        status="pending",
    )
    session.add(approval)
    await session.commit()
    await session.refresh(approval)
    return approval


async def list_approvals(
    session: AsyncSession,
    *,
    customer_id: str,
    status: str | None = None,
    limit: int = 100,
) -> list[Approval]:
    stmt = select(Approval).where(Approval.customer_id == customer_id)
    if status:
        stmt = stmt.where(Approval.status == status)
    stmt = stmt.order_by(Approval.created_at.desc()).limit(limit)
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def create_reminder(
    session: AsyncSession,
    *,
    customer_id: str,
    agent_name: str,
    user_id: str | None,
    text: str,
    due_at: datetime,
    recurrence: str | None = None,
    run_task: bool = False,
    conversation_id: str | None = None,
) -> Reminder:
    reminder = Reminder(
        customer_id=customer_id,
        agent_name=agent_name,
        user_id=user_id,
        text=text.strip(),
        due_at=due_at,
        recurrence=recurrence,
        run_task=run_task,
        conversation_id=conversation_id,
        status="pending",
    )
    session.add(reminder)
    await session.commit()
    await session.refresh(reminder)
    return reminder


async def list_reminders(
    session: AsyncSession,
    *,
    customer_id: str,
    agent_name: str,
    user_id: str | None,
    status: str | None = "pending",
) -> list[Reminder]:
    stmt = select(Reminder).where(
        Reminder.customer_id == customer_id,
        Reminder.agent_name == agent_name,
    )
    if user_id:
        stmt = stmt.where(Reminder.user_id == user_id)
    if status:
        stmt = stmt.where(Reminder.status == status)
    stmt = stmt.order_by(Reminder.due_at.asc())
    result = await session.execute(stmt)
    return list(result.scalars().all())
