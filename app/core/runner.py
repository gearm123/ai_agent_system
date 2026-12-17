"""One runner for every agent. The model loop, the database, and tool gating live here."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from contextvars import ContextVar
from dataclasses import replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.connectors import mcp_client
from app.connectors.api_connections import API_TOOL, is_api_tool
from app.core import usage_limit
from app.core.client_actions import PANE_EDIT_TOOLS
from app.core.approvals import queue_approval, summarize_action
from app.core.changes import ChangeNotSaved, abandon_change, begin_change, post_changes, prepare_change, record_change, refusal, with_static_body
from app.core.write_paths import is_read
from app.core.write_policy import BLOCKED_MESSAGE, decide_write
from app.core.context_builder import (
    company_api_guide_section,
    connection_guides_section,
    insert_data_sources,
    instruction_sections,
    load_notes,
    section_sizes,
)
from app.core.result_shaper import shape_result, shaping_kind
from app.core.run_log import (
    SELECTABLE_MODELS,
    logged_tokens,
    next_call_number,
    record_event,
    record_gemini_call,
    record_tool_call,
    request_document,
    response_facts,
)
from app.core.handoff_claims import NUDGE as HANDOFF_NUDGE, claims_handoff, honest_reply
from app.core.handoff import (
    HANDOFF_REPLY,
    message_asks_for_a_person,
    notify_waiting_staff,
    pass_to_team,
)
from app.core.registry import Registry
from app.companies import current_company, load_company, overlay
from app.companies.events import flush_connection_events
from app.knowledge.access import (
    declarations_for,
    effective_sources,
    records_enabled,
    sources_with_embeddings,
    visible_tools,
    without_unindexed_knowledge,
)
from app.knowledge import records
from app.knowledge.catalog import sources_section
from app.tools import excel_pane, word_pane
from app.tools.company_api import connection_spec
from app.tools.delegation import PARALLEL_LIMIT, prepare_delegate_declarations
from app.core.schema_validate import SchemaError, filter_and_validate
from app.core.types import AgentConfig, RunResult, StepSummary, ToolContext
from app.db.models import AgentRun, Conversation, Customer, CustomerConfig, CustomerSource, TwilioConnection, User, utcnow
from app.db.repositories import (
    add_message,
    create_conversation,
    create_run,
    finish_run,
    get_conversation,
    list_messages,
    touch_conversation,
)
from app.llm.gemini_client import GeminiClient, GeminiNotConfigured
from app.llm.history import from_gemini_response, history_composition, to_gemini_contents, token_usage, trim_history
from app.tools.input_documents import prepare_documents
from app.logging_config import conversation_id_var, run_id_var

logger = logging.getLogger(__name__)

# Staff-only tools. A chat run with no signed-in user (a website visitor) never gets them.
VISITOR_BLOCKED_TOOLS = {
    "email_send",
    "email_draft_reply",
    "word_create_document",
    "word_fill_placeholders",
    "word_replace_text",
    "word_append_paragraph",
    "gmail_reply_email",
    "gmail_create_draft",
    "google_calendar_create_event",
    "google_calendar_update_event",
    "google_calendar_cancel_event",
    "outlook_send_email",
    "outlook_reply_email",
    "outlook_create_draft",
    "outlook_create_event",
    "outlook_update_event",
    "outlook_cancel_event",
    "create_reminder",
    "list_reminders",
    "delegate_to_agent",
    "request_approval",
    "drive_upload_file",
    "drive_move_file",
    "drive_create_draft_document",
    "send_sms",
}
VISITOR_RECORDS_NOTE = (
    "The company records source holds records the company publishes to visitors. "
    "Search it too, and you may answer from it as well as from the website."
)
_reply_ids: ContextVar[set[str] | None] = ContextVar("reply_ids", default=None)
_DRIVE_ID = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9_-]{28,}(?![A-Za-z0-9_-])")
_MADE_UP_ID = re.compile(r"\bitem_[A-Za-z0-9_.:-]{4,}\b", re.IGNORECASE)

SECRET_KEYS = {
    "password",
    "token",
    "api_key",
    "authorization",
    "secret",
    "smtp_password",
    "imap_password",
    "google_service_account_json",
}


# The dating coach's answer when the model gave no text twice. Its apps treat a line starting with ⏸ as a note.
NO_REPLY = "⏸ No reply came back: try again"
WRITE_DONE = "Done. This change has been carried out. It is not waiting for approval."

active_runs: set[str] = set()  # runs executing in this process; a row left "running" by a killed one is not here


class _Stopped(Exception):
    """The user asked this run to stop."""


async def _team_was_told(session: AsyncSession, conversation) -> bool:
    """A handoff on this conversation reached the team."""
    await session.refresh(conversation)
    if conversation.handled_by == "human":
        return True
    return conversation.escalated_at is not None and (conversation.escalation_contact or {}).get("delivered", True)


async def _stop_requested(session: AsyncSession, run_id: str) -> bool:
    return bool(await session.scalar(select(AgentRun.stop_requested).where(AgentRun.id == run_id)))


async def run_agent(
    *,
    session: AsyncSession,
    agent: AgentConfig,
    settings: Settings,
    registry: Registry,
    gemini: GeminiClient,
    agents: dict[str, AgentConfig],
    customer_id: str,
    conversation_id: str | None,
    user_id: str | None,
    message: str | None,
    task: str | None,
    documents: list[dict] | None = None,
    context: dict[str, Any] | None,
    trigger: str,
    delegation_depth: int = 0,
    parent_run_id: str | None = None,
    parent_conversation_id: str | None = None,
    internal: bool = False,  # the message is for the model only, and the chat does not show it
    pane: Any = None,  # the Office task pane this staff message came from
) -> RunResult:
    text = (message if trigger in {"chat", "event"} else task) or ""
    text = text.strip()
    if not text:
        raise ValueError("A message or task is required.")
    if agent.name == "dating-coach" and settings.dating_coach_model.strip():
        agent = replace(agent, model=settings.dating_coach_model.strip())
    elif agent.name != "dating-coach":  # the company's model, read once here so a change applies from the next run
        owner = await session.get(Customer, customer_id)
        if owner is not None and owner.ai_model in SELECTABLE_MODELS:
            agent = replace(agent, model=owner.ai_model)
    if trigger == "delegation":
        agent = replace(agent, tools=[name for name in agent.tools if name != "delegate_to_agent"])

    if user_id is None and trigger == "chat":
        agent = replace(agent, tools=[name for name in agent.tools if name not in VISITOR_BLOCKED_TOOLS])

    conversation = await _open_conversation(
        session,
        customer_id=customer_id,
        agent_name=agent.name,
        conversation_id=conversation_id,
        user_id=user_id,
        trigger=trigger,
        title=text if trigger in {"chat", "delegation"} and not internal else None,
        parent_conversation_id=parent_conversation_id,
    )
    conversation_token = conversation_id_var.set(conversation.id)
    run = await create_run(
        session,
        customer_id=customer_id,
        agent_name=agent.name,
        conversation_id=conversation.id,
        trigger=trigger,
        parent_run_id=parent_run_id,
    )
    run_token = run_id_var.set(run.id)
    # At the monthly limit a new run does not start. A delegated run belongs to the run that is already going.
    limit_reached = trigger != "delegation" and await usage_limit.blocked(session, settings.server, customer_id)
    # Connected (MCP) tools are for live requests from staff only, never for visitors or automation.
    if not limit_reached and user_id is not None and "staff" == await _write_caller(
        session,
        customer_id=customer_id,
        user_id=user_id,
        trigger=trigger,
        conversation=conversation,
        parent_run_id=parent_run_id,
    ):
        connected = await mcp_client.company_specs(session, settings, customer_id)
        if connected:
            registry = registry.extended(connected)
            agent = replace(agent, tools=[*agent.tools, *(spec.name for spec in connected)])
    # Client tools exist only for a live staff message sent from a pane in that host.
    if pane is not None and trigger == "chat" and user_id is not None and not limit_reached:
        offered = [*word_pane.specs(pane.host), *excel_pane.specs(pane.host)]
        if offered:
            registry = registry.extended(offered)
            agent = replace(
                agent,
                tools=[*agent.tools, *(spec.name for spec in offered)],
                instructions=f"{agent.instructions}\n{excel_pane.GUIDE if pane.host == 'Excel' else word_pane.GUIDE}",
            )
    logger.info("Run started trigger=%s agent=%s", trigger, agent.name)

    content: dict[str, Any] = {"text": text, **({"internal": True} if internal else {})}
    images: dict[int, tuple[str, bytes]] = {}  # kept in memory for this run only
    attached = prepare_documents(documents, max_chars=settings.tool_result_max_chars, images=images)
    if attached:
        content["documents"] = attached
    user_message = await add_message(
        session,
        conversation_id=conversation.id,
        run_id=run.id,
        role="user",
        type="text" if trigger in {"chat", "delegation"} and not internal else "event",
        content=content,
    )
    turn_images = {user_message.id: images}

    sources = await effective_sources(
        session,
        customer_id=customer_id,
        user_id=user_id,
        agent=agent,
    )
    company = await load_company(session, settings, customer_id)
    agent, registry = with_api_connections(agent, registry, company)
    if user_id is None and trigger == "chat":
        agent, sources = await visitor_records(session, agent, sources, company, customer_id)
    # send_sms is for a live staff request to a staff agent (not a customer-facing one) of a company with Twilio.
    if (
        user_id is not None
        and not limit_reached
        and "capture_lead" not in agent.tools
        and await session.scalar(select(TwilioConnection.id).where(TwilioConnection.company_id == customer_id))
        and "staff" == await _write_caller(
            session, customer_id=customer_id, user_id=user_id, trigger=trigger,
            conversation=conversation, parent_run_id=parent_run_id,
        )
    ):
        agent = replace(agent, tools=[*agent.tools, "send_sms"])
    bound = overlay(settings, company)
    company_token = current_company.set(company)
    playbook = ""
    if agent.name == "dating-coach":
        config = await session.get(CustomerConfig, customer_id)
        playbook = (config.dating_playbook if config else "") or ""
    tool_names = without_unindexed_knowledge(
        visible_tools(agent, sources, records=records_enabled(bound)),
        await sources_with_embeddings(session, customer_id, sources) if bound.semantic_search_enabled else set(),
    )
    pending: list[str] = []
    delegations: list[dict[str, Any]] = []
    steps: list[StepSummary] = []
    input_tokens = 0
    output_tokens = 0
    thinking_tokens = 0
    cached_tokens = 0
    call_usage: list[dict[str, int | None]] = []
    saw_usage = False
    reply = ""
    seen_ids: set[str] = set()
    ids_token = _reply_ids.set(seen_ids)
    status = "completed"
    error: str | None = None
    prompt_snapshot = None
    speaker = ""
    speaker_role = ""
    speaker_email = ""
    if user_id:
        person = await session.get(User, user_id)
        if person is not None and person.name:
            speaker = person.name.strip()
            speaker_role = (person.role or "").strip()
            speaker_email = (person.email or "").strip()

    try:
        active_runs.add(run.id)
        if conversation.handled_by == "human":
            await notify_waiting_staff(session, conversation, text, bound)
            status = "with_human"
        elif limit_reached:
            visitor = user_id is None and trigger == "chat"
            reply = usage_limit.blocked_reply(text, visitor=visitor, contact_email=bound.company_contact_email)
            status = "limit_reached"
            error = "the monthly usage limit was reached"
            if visitor:  # the existing handoff, so the visitor and the lead are not lost
                await pass_to_team(
                    session,
                    conversation,
                    reason="the assistant is unavailable: monthly usage limit reached",
                    summary=text,
                    settings=bound,
                    run_id=run.id,
                )
            await _say(session, conversation.id, run.id, reply)
            await record_event(
                session, run_id=run.id, conversation_id=conversation.id, seq=1, kind="usage_limit", detail={}
            )
            await record_event(
                session,
                run_id=run.id,
                conversation_id=conversation.id,
                seq=2,
                kind="final_reply",
                detail={"source": "usage_limit", "call_number": 0},
            )
        elif trigger == "chat" and not internal and agent.name != "dating-coach" and message_asks_for_a_person(text):
            await pass_to_team(
                session,
                conversation,
                reason="customer asked for a person",
                summary=text,
                settings=bound,
                run_id=run.id,
            )
            reply = HANDOFF_REPLY
            status = "with_human"
            await _say(session, conversation.id, run.id, reply)
            await record_event(
                session,
                run_id=run.id,
                conversation_id=conversation.id,
                seq=1,
                kind="escalation",
                detail={"reason": "customer asked for a person"},
            )
            await record_event(
                session,
                run_id=run.id,
                conversation_id=conversation.id,
                seq=2,
                kind="final_reply",
                detail={"source": "escalation", "call_number": 0},
            )
        else:
            tool_errors = 0
            extended = False
            follow_up: str | None = None
            # The dating coach shows one message per turn: no retry checks, and only the last text.
            single_reply = agent.name == "dating-coach"
            held = ""  # its text that came with tool calls, not shown yet
            nudge: str | None = None
            # A customer must never be told the team has their request when it does not.
            guard_claims = trigger != "delegation" and "escalate_to_human" in tool_names and not speaker
            claim_retried = False
            looked = False
            used_tools = False
            weak_search = False
            empty_find = False
            read_website = False
            used_website = False
            browsed_items = False
            strong_search = False
            hebrew_query = False
            coverage: dict[str, dict] = {}
            call_number = 0
            event_seq = 0
            pending_trigger: str | None = None
            final_call = 0

            async def event(kind: str, detail: dict) -> None:
                nonlocal event_seq
                event_seq += 1
                await record_event(
                    session,
                    run_id=run.id,
                    conversation_id=conversation.id,
                    seq=event_seq,
                    kind=kind,
                    detail=detail,
                )

            async def one_call(
                *,
                trigger: str | None,
                note: str,
                system_instruction: str,
                contents: list[Any],
                declarations: list[Any],
                sections: dict[str, int],
                history: dict[str, int],
                rules_text: str,
                instructions_text: str,
                note_ids: list[str],
            ) -> Any:
                nonlocal call_number, final_call
                if await _stop_requested(session, run.id):
                    raise _Stopped
                call_number = await next_call_number(session, run.id)
                final_call = call_number
                if history.get("compacted_results"):
                    await event(
                        "compaction",
                        {
                            "call_number": call_number,
                            "compacted": history["compacted_results"],
                            "full": history["full_results"],
                        },
                    )
                started_at = utcnow()
                started = time.perf_counter()
                chat_model = agent.model or settings.gemini_model
                response = await gemini.generate(
                    model=chat_model,
                    system_instruction=system_instruction,
                    contents=contents,
                    declarations=declarations,
                    temperature=None,
                    # Short chat replies need little thinking.
                    **({"thinking_level": "low"} if agent.name == "dating-coach" else {}),
                )
                duration_ms = int((time.perf_counter() - started) * 1000)
                neutral_now = from_gemini_response(response)
                kind, finish, safety = response_facts(response, neutral_now)
                await record_gemini_call(
                    session,
                    run_id=run.id,
                    conversation_id=conversation.id,
                    call_number=call_number,
                    started_at=started_at,
                    finished_at=utcnow(),
                    duration_ms=duration_ms,
                    model=chat_model,
                    temperature=None,
                    thinking_budget=None,
                    tokens=logged_tokens(response),
                    sections=sections,
                    history=history,
                    tool_names=[spec.name for spec in declarations],
                    rules_text=rules_text,
                    instructions_text=instructions_text,
                    declarations=declarations,
                    note_ids=note_ids,
                    response_kind=kind,
                    finish_reason=finish,
                    safety=safety,
                    system_note=note,
                    trigger=trigger,
                    request_body=request_document(
                        settings=bound,
                        model=chat_model,
                        temperature=None,
                        thinking_budget=None,
                        tool_mode="automatic_function_calling_disabled",
                        system_instruction=system_instruction,
                        declarations=declarations,
                        contents=contents,
                    ),
                )
                _add_usage(token_usage(response), call_usage, history["history_messages"], history["history_chars"])
                if note_ids:
                    await event("note_used", {"call_number": call_number, "note_ids": note_ids})
                return response

            for old in await list_messages(session, conversation.id):
                remember_ids(seen_ids, getattr(old, "content", None))
            for step in range(agent.max_steps):
                # Over budget: one last call without tools, so the user still gets an answer.
                out_of_budget = input_tokens >= bound.input_token_budget
                history = await list_messages(session, conversation.id)
                trimmed = trim_history(history, settings.history_message_limit)
                notes = await load_notes(
                    session,
                    customer_id=customer_id,
                    agent_name=agent.name,
                    user_id=user_id,
                    message=text,
                    limit=settings.memory_note_limit,
                    thread_key=conversation.thread_key,
                )
                parts = instruction_sections(
                    agent,
                    bound,
                    notes,
                    user_name=speaker,
                    user_role=speaker_role,
                    user_email=speaker_email,
                    sources=sources,
                    tool_names=tool_names,
                    playbook=playbook,
                )
                system_instruction = (
                    f"{parts['instructions']}\n\n{parts['person']}{parts['clock']}\n\n{parts['rules']}"
                )
                if parts["notes"]:
                    system_instruction = f"{system_instruction}\n\nRelevant notes:\n{parts['notes']}"
                source_map = await sources_section(
                    session,
                    agent=agent,
                    customer_id=customer_id,
                    sources=sources,
                    context=context or {},
                )
                system_instruction = insert_data_sources(system_instruction, source_map)
                system_instruction = insert_data_sources(system_instruction, company_api_guide_section(bound, tool_names))
                system_instruction = insert_data_sources(system_instruction, connection_guides_section(company, tool_names))
                call_note = ""
                call_trigger = None
                if follow_up:
                    call_note = (
                        f"You said you would do {follow_up}. Do it now, or give your final answer."
                    )
                    call_trigger = pending_trigger
                    system_instruction = f"{system_instruction}\n\n{call_note}"
                    follow_up = None
                    pending_trigger = None
                if nudge:
                    call_note = nudge
                    call_trigger = pending_trigger
                    system_instruction = f"{system_instruction}\n\n{call_note}"
                    nudge = None
                    pending_trigger = None
                if out_of_budget:
                    call_note = _BUDGET_NOTE
                    call_trigger = "token_budget"
                    system_instruction = f"{system_instruction}\n\n{call_note}"
                    await event("token_budget", {"system_note": call_note})
                contents = to_gemini_contents(trimmed, turn_images)
                composition = history_composition(trimmed)
                history_messages, history_chars = composition["history_messages"], composition["history_chars"]
                declarations = [] if out_of_budget else await prepare_delegate_declarations(
                    session,
                    declarations_for(registry, tool_names, sources),
                    customer_id=customer_id,
                    user_id=user_id,
                    agents=agents,
                )
                sections = {
                    "instructions": len(parts["instructions"]),
                    "person": len(parts["person"]),
                    "clock": len(parts["clock"]),
                    "rules": len(parts["rules"]),
                    "data_sources": len(source_map or ""),
                    "notes": len(parts["notes"]),
                    "page_context": 0,
                }
                if bound.debug_prompts:
                    sizes = section_sizes(system_instruction)
                    sizes["history_messages"] = history_messages
                    sizes["history_chars"] = history_chars
                    prompt_snapshot = {
                        "system_instruction": system_instruction,
                        "tools": [
                            {"name": spec.name, "description": spec.description}
                            for spec in declarations
                        ],
                        "sections": sizes,
                    }
                response = await one_call(
                    trigger=call_trigger,
                    note=call_note,
                    system_instruction=system_instruction,
                    contents=contents,
                    declarations=declarations,
                    sections=sections,
                    history=composition,
                    rules_text=parts["rules"],
                    instructions_text=parts["instructions"],
                    note_ids=[note.id for note in notes],
                )
                neutral = from_gemini_response(response)
                if (not neutral or (single_reply and _says_nothing(neutral))) and not out_of_budget and not held:
                    response = await one_call(
                        trigger="empty_response_retry",
                        note="",
                        system_instruction=system_instruction,
                        contents=contents,
                        declarations=declarations,
                        sections=sections,
                        history=composition,
                        rules_text=parts["rules"],
                        instructions_text=parts["instructions"],
                        note_ids=[note.id for note in notes],
                    )
                    neutral = from_gemini_response(response)
                if any(item.get(key) is not None for item in call_usage for key in ("input", "output", "thinking", "cached")):
                    saw_usage = True
                    input_tokens = sum(item["input"] or 0 for item in call_usage)
                    output_tokens = sum(item["output"] or 0 for item in call_usage)
                    thinking_tokens = sum(item["thinking"] or 0 for item in call_usage)
                    cached_tokens = sum(item["cached"] or 0 for item in call_usage)
                if out_of_budget:
                    reply = "\n".join(
                        str(item.content.get("text") or "") for item in neutral if item.type == "text"
                    ).strip()
                    reply = strip_reply(reply) if reply else _BUDGET_FALLBACK
                    if single_reply and _mode_only(reply):
                        reply = NO_REPLY
                    if guard_claims and claims_handoff(reply) and not await _team_was_told(session, conversation):
                        reply = honest_reply(reply)
                    plain = reply
                    reply = _with_coverage(plain, coverage)
                    if reply != plain:
                        await event("partial_read", {"text": reply[len(plain):].strip()})
                        await _visible(session, conversation.id, run.id, reply)
                    else:
                        await _say(session, conversation.id, run.id, reply)
                    await event("final_reply", {"source": "token_budget", "call_number": final_call})
                    break
                if not neutral and held and not out_of_budget:
                    reply = held
                    await _visible(session, conversation.id, run.id, reply)
                    await event("final_reply", {"source": "gemini", "call_number": final_call})
                    break
                if not neutral or (single_reply and _says_nothing(neutral)):
                    reply = NO_REPLY if single_reply else "I could not produce a reply for this request. Please try again."
                    await _say(session, conversation.id, run.id, reply)
                    await event("final_reply", {"source": "empty", "call_number": final_call})
                    break

                calls = [item for item in neutral if item.type == "function_call"]
                texts = [item.content.get("text") or "" for item in neutral if item.type == "text"]
                reply = "\n".join(part for part in texts if part).strip()
                if single_reply:
                    reply = _texting(_untagged(next((part.strip() for part in reversed(texts) if not _mode_only(part)), "")))
                    if calls:  # text sent with a tool call arrives as an aside
                        asides = [str(item.content.get("text") or "").strip() for item in neutral if item.type == "aside"]
                        held = _texting(_untagged(next((part for part in reversed(asides) if not _mode_only(part)), held)))
                false_claim = (
                    guard_claims
                    and bool(reply)
                    and claims_handoff(reply)
                    and not await _team_was_told(session, conversation)
                )
                continue_claim = false_claim and not calls and not claim_retried and step + 1 < agent.max_steps
                blocked = false_claim and not calls and not continue_claim
                continue_promise = (
                    not calls
                    and bool(reply)
                    and not extended
                    and step + 1 < agent.max_steps
                    and _announces_action(reply)
                )
                continue_absence = (
                    agent.name != "orchestrator"
                    and not _outside_capabilities(reply)
                    and not calls
                    and bool(reply)
                    and not continue_promise
                    and not extended
                    and not looked
                    and step + 1 < agent.max_steps
                    and _claims_absence(reply)
                )
                continue_hebrew = (
                    not calls
                    and bool(reply)
                    and not continue_promise
                    and not continue_absence
                    and not extended
                    and weak_search
                    and not strong_search
                    and not hebrew_query
                    and step + 1 < agent.max_steps
                )
                continue_lookup = (
                    agent.name != "orchestrator"
                    and not _outside_capabilities(reply)
                    and not calls
                    and bool(reply)
                    and not continue_promise
                    and not continue_absence
                    and not continue_hebrew
                    and not extended
                    and not used_tools
                    and not _asks_to_choose(reply)
                    and step + 1 < agent.max_steps
                    and (
                        _expresses_inability(reply)
                        or (_conditional_offer(reply) and not _announces_action(reply))
                    )
                )
                continue_find = (
                    agent.name != "orchestrator"
                    and not calls
                    and bool(reply)
                    and not continue_promise
                    and not continue_absence
                    and not extended
                    and empty_find
                    and _claims_absence(reply)
                    and step + 1 < agent.max_steps
                )
                continue_which = (
                    agent.name != "orchestrator"
                    and bool(sources)
                    and not calls
                    and bool(reply)
                    and not continue_promise
                    and not continue_absence
                    and not continue_hebrew
                    and not continue_lookup
                    and not continue_find
                    and not extended
                    and not browsed_items
                    and step + 1 < agent.max_steps
                    and _WHICH_FILE.search(reply) is not None
                )
                continue_website = (
                    agent.name != "orchestrator"
                    and "website" in sources
                    and used_website
                    and not calls
                    and bool(reply)
                    and not continue_promise
                    and not continue_absence
                    and not continue_hebrew
                    and not continue_lookup
                    and not continue_find
                    and not continue_which
                    and not extended
                    and not read_website
                    and step + 1 < agent.max_steps
                    and (_claims_absence(reply) or _WEBSITE_ABSENCE.search(reply) is not None)
                )
                extra = continue_claim or (not blocked and not single_reply and (
                    continue_promise or continue_absence or continue_hebrew or continue_lookup or continue_find
                    or continue_which or continue_website
                ))
                notice = "" if extra or blocked or calls or not reply else _coverage_notice(coverage)
                if notice:
                    await event("partial_read", {"text": notice})
                    reply = f"{reply}\n\n{notice}".strip()

                for item in neutral:
                    if item.type == "text" and not str(item.content.get("text") or "").strip():
                        continue
                    if item.type == "text" and (extra or notice or single_reply or false_claim):
                        continue
                    content = item.content
                    if item.type == "text":
                        content = {**content, "text": strip_reply(str(content.get("text") or ""))}
                    await add_message(
                        session,
                        conversation_id=conversation.id,
                        run_id=run.id,
                        role=item.role,
                        type=item.type,
                        content=content,
                    )
                if extra or false_claim:  # kept for the record, never shown
                    for item in neutral:
                        if item.type != "text" or not str(item.content.get("text") or "").strip():
                            continue
                        await add_message(
                            session,
                            conversation_id=conversation.id,
                            run_id=run.id,
                            role=item.role,
                            type="aside",
                            content=item.content,
                        )
                if blocked:
                    reply = honest_reply(reply)
                    await _visible(session, conversation.id, run.id, reply)
                    await event("handoff_claim_blocked", {})
                    await event("final_reply", {"source": "handoff_guard", "call_number": final_call})
                    break
                if extra:
                    if continue_claim:
                        pending_trigger = "handoff_claim"
                        nudge_text = nudge = HANDOFF_NUDGE
                    elif continue_promise:
                        follow_up = _announced_action(reply)
                        pending_trigger = "offer" if _is_offer(reply) else "announced_action"
                        nudge_text = f"You said you would do {follow_up}. Do it now, or give your final answer."
                    elif continue_absence:
                        pending_trigger = "absence"
                        nudge_text = "You haven't searched yet. Search the relevant sources first, then answer."
                        nudge = nudge_text
                    elif continue_hebrew:
                        pending_trigger = "hebrew_retry"
                        nudge_text = "Retry the search with Hebrew terms before answering."
                        nudge = nudge_text
                    elif continue_find:
                        pending_trigger = "find_retry"
                        nudge_text = (
                            "A search inside the file found 0 matches for those words. Before answering, "
                            "try again in the same file with other forms of the term: abbreviations, short forms, "
                            "and code-style names such as variable or command-line argument names. Use a regex if "
                            "it helps, or read the relevant part of the file. Only say it isn't there if those also "
                            "find nothing."
                        )
                        nudge = nudge_text
                    elif continue_which:
                        pending_trigger = "which_file"
                        nudge_text = (
                            "Search your sources first. Only ask which one if the search returns several "
                            "plausible matches; then list them by name."
                        )
                        nudge = nudge_text
                    elif continue_website:
                        pending_trigger = "website_read"
                        nudge_text = "Before saying it's not there, list the website's pages and read the most relevant one (usually the main page), then answer."
                        nudge = nudge_text
                    else:
                        pending_trigger = "search_first"
                        nudge_text = "Search your connected sources before answering."
                        nudge = nudge_text
                    await event("extra_call", {"trigger": pending_trigger, "system_note": nudge_text})
                    if continue_claim:
                        claim_retried = True
                    else:
                        extended = True
                elif notice and reply:
                    await _visible(session, conversation.id, run.id, reply)
                elif single_reply and reply and not calls:
                    await _visible(session, conversation.id, run.id, reply)
                if calls:
                    used_tools = True
                    ctx = _tool_context(
                        agent=agent,
                        settings=bound,
                        session=session,
                        customer_id=customer_id,
                        user_id=user_id,
                        conversation_id=conversation.id,
                        run_id=run.id,
                        context=context or {},
                        delegation_depth=delegation_depth,
                        gemini=gemini,
                        registry=registry,
                        agents=agents,
                        data_sources=sources,
                        parent_conversation_id=parent_conversation_id,
                        parent_run_id=parent_run_id,
                    )
                    ctx.pane = pane
                    ctx.caller = await _write_caller(
                        session,
                        customer_id=customer_id,
                        user_id=user_id,
                        trigger=trigger,
                        conversation=conversation,
                        parent_run_id=parent_run_id,
                    )
                    handed_off = False
                    outcomes = await _run_tool_calls(
                        calls,
                        ctx=ctx,
                        agent=agent,
                        registry=registry,
                        settings=settings,
                    )
                    for call, outcome in zip(calls, outcomes, strict=True):
                        call_name = str(call.content.get("name") or "")
                        if outcome is None:  # every call still gets a response, so the history stays valid
                            await add_message(
                                session,
                                conversation_id=conversation.id,
                                run_id=run.id,
                                role="tool",
                                type="function_response",
                                content={
                                    "id": call.content.get("id"),
                                    "name": call.content.get("name"),
                                    "result": {"error": "Not run: the user stopped this run."},
                                },
                            )
                            continue
                        result, approval_id, clean_args, duration_ms, started_at, finished_at, sent_chars, truncated_for_model = outcome
                        if _counts_as_looked(call_name):
                            looked = True
                        if call_name.startswith(("search_items", "search_knowledge")):
                            if _has_hebrew(str(clean_args.get("query") or "")) or _expanded_hebrew(result):
                                hebrew_query = True
                            strength = _search_strength(result)
                            if strength == "weak":
                                weak_search = True
                            elif strength == "strong":
                                strong_search = True
                        if call_name.endswith("_website"):
                            used_website = True
                        if call_name.startswith(("search_items_", "list_items_")):
                            browsed_items = True
                        if call_name in ("read_item_website", "read_items_website"):
                            read_website = True
                        if call_name.startswith("find_in_item") and "error" not in result and result.get("matches") == []:
                            empty_find = True
                        if approval_id:
                            pending.append(approval_id)
                        elif result.get("status") == "pending_approval" and result.get("approval_id"):
                            pending.append(str(result["approval_id"]))
                        if result.get("status") == "handed_off":
                            handed_off = True
                        elif call_name != "delegate_to_agent" and "error" in result:
                            tool_errors += 1
                        if call_name == "delegate_to_agent":
                            delegations.append(
                                {
                                    "agent": str(result.get("agent") or clean_args.get("agent_name") or ""),
                                    "status": str(result.get("status") or "error"),
                                    "run_id": result.get("run_id"),
                                    "approval_ids": list(result.get("approval_ids") or []),
                                }
                            )
                        shown, sent_chars, truncated_for_model = _for_model(
                            call_name, clean_args, registry.get(call_name), result, settings, sent_chars, truncated_for_model
                        )
                        remember_ids(seen_ids, result)
                        _remember_read(coverage, call_name, clean_args, result)
                        steps.append(
                            StepSummary(
                                name=call_name,
                                args=clean_args,
                                result=_short(result),
                            )
                        )
                        await add_message(
                            session,
                            conversation_id=conversation.id,
                            run_id=run.id,
                            role="tool",
                            type="function_response",
                            content={
                                "id": call.content.get("id"),
                                "name": call.content.get("name"),
                                "result": shown,
                                "duration_ms": duration_ms,
                            },
                        )
                        await record_tool_call(
                            session,
                            run_id=run.id,
                            conversation_id=conversation.id,
                            gemini_call_number=call_number,
                            name=call_name,
                            started_at=started_at,
                            finished_at=finished_at,
                            duration_ms=duration_ms,
                            arguments=clean_args,
                            result=result,
                            result_chars=sent_chars,
                            truncated_before_model=truncated_for_model,
                        )
                        if approval_id:
                            await event("approval", {"approval_id": approval_id, "action": call_name})
                        if call_name == "save_note":
                            await event("note_saved", {"text": str(clean_args.get("content") or clean_args.get("text") or "")})
                        if call_name == "create_reminder":
                            await event("reminder", {"text": str(clean_args.get("text") or ""), "due_at": str(clean_args.get("due_at") or "")})
                        if call_name == "delegate_to_agent":
                            await event(
                                "delegation",
                                {
                                    "agent": str(result.get("agent") or clean_args.get("agent_name") or ""),
                                    "child_run_id": result.get("run_id"),
                                    "status": str(result.get("status") or ""),
                                },
                            )
                    if None in outcomes:
                        raise _Stopped
                    if handed_off:
                        await session.refresh(conversation)
                    stop_for_errors = trigger != "delegation" and tool_errors >= 2
                    if handed_off or stop_for_errors:
                        if stop_for_errors and conversation.handled_by != "human":
                            await pass_to_team(
                                session,
                                conversation,
                                reason="the assistant could not complete the request after repeated tool errors",
                                summary=text,
                                settings=bound,
                                run_id=run.id,
                            )
                        plain = HANDOFF_REPLY
                        reply = _with_coverage(plain, coverage)
                        status = "with_human"
                        if reply != plain:
                            await event("partial_read", {"text": reply[len(plain):].strip()})
                            await _visible(session, conversation.id, run.id, reply)
                        else:
                            await _say(session, conversation.id, run.id, reply)
                        await event("escalation", {"reason": "handed off" if handed_off else "repeated tool errors"})
                        await event("final_reply", {"source": "escalation", "call_number": final_call})
                        break
                    # A reply that only saved a note is finished. Asking again invites a second, invented turn.
                    if held and all(str(call.content.get("name") or "") == "save_note" for call in calls):
                        reply = held
                        await _visible(session, conversation.id, run.id, reply)
                        await event("final_reply", {"source": "gemini", "call_number": final_call})
                        break
                    continue

                if extra:
                    continue
                if not reply:
                    reply = NO_REPLY if single_reply else "I could not produce a reply for this request. Please try again."
                    await _say(session, conversation.id, run.id, reply)
                    await event("final_reply", {"source": "empty", "call_number": final_call})
                else:
                    await event("final_reply", {"source": "gemini", "call_number": final_call})
                break
            else:
                if trigger == "delegation":
                    status = "step_limit"
                    error = "the assistant reached its step limit"
                    await event("step_limit", {})
                    await event("final_reply", {"source": "step_limit", "call_number": final_call})
                else:
                    await pass_to_team(
                        session,
                        conversation,
                        reason="the assistant reached its step limit",
                        summary=text,
                        settings=bound,
                        run_id=run.id,
                    )
                    plain = HANDOFF_REPLY
                    reply = _with_coverage(plain, coverage)
                    status = "with_human"
                    if reply != plain:
                        await event("partial_read", {"text": reply[len(plain):].strip()})
                        await _visible(session, conversation.id, run.id, reply)
                    else:
                        await _say(session, conversation.id, run.id, reply)
                    await event("step_limit", {})
                    await event("escalation", {"reason": "the assistant reached its step limit"})
                    await event("final_reply", {"source": "step_limit", "call_number": final_call})
    except _Stopped:
        status = "stopped"
        reply = "Stopped."
        await _say(session, conversation.id, run.id, reply)
    except GeminiNotConfigured as exc:
        status = "failed"
        error = str(exc)
        reply = "The language model is not configured. Set GEMINI_API_KEY and try again."
        await _safe_note(session, conversation.id, run.id, reply)
    except Exception as exc:
        logger.exception("Run failed")
        status = "failed"
        error = str(exc)
        reply = "I could not complete this request. Please try again."
        await _safe_note(session, conversation.id, run.id, reply)
    finally:
        active_runs.discard(run.id)
        await finish_run(
            session,
            run,
            status=status,
            steps=len(steps),
            input_tokens=input_tokens if saw_usage else None,
            output_tokens=output_tokens if saw_usage else None,
            thinking_tokens=thinking_tokens if saw_usage else None,
            cached_tokens=cached_tokens if saw_usage else None,
            call_usage=call_usage or None,
            error=error,
            prompt_snapshot=prompt_snapshot,
        )
        if trigger != "delegation":  # a delegated agent's writes are listed by the run that asked
            try:
                await post_changes(session, run_id=run.id, conversation_id=conversation.id)
            except Exception:
                logger.exception("Could not post the changes message")
        logger.info("Run finished status=%s steps=%s", status, len(steps))
        if trigger != "delegation" and not limit_reached:  # what this run cost may have crossed a warning level
            try:
                await usage_limit.blocked(session, settings.server, customer_id)
            except Exception:
                logger.exception("Could not check the usage limit")
        reply = strip_reply(reply)
        current_company.reset(company_token)
        run_id_var.reset(run_token)
        conversation_id_var.reset(conversation_token)
        _reply_ids.reset(ids_token)
    return RunResult(
        conversation_id=conversation.id,
        run_id=run.id,
        reply=reply,
        steps=steps,
        pending_approvals=pending,
        status=status,
        handled_by=conversation.handled_by,
        error=error,
        delegations=delegations,
    )


def _untagged(text: str) -> str:
    """The coach's reply without leading bracket tags such as "[genuine]". Its mode line stays."""
    from app.api.drafts import strip_tags  # the API modules import this one

    return strip_tags(text)


def _mode_only(text: str) -> bool:
    """Nothing to show: empty, or only the coach's mode line."""
    from app.api.drafts import split_mode  # the API modules import this one

    return not split_mode(text.strip())[2].strip()


def _says_nothing(items: list) -> bool:
    """A response with no tool call and no text a user would see."""
    if any(item.type == "function_call" for item in items):
        return False
    return all(_mode_only(str(item.content.get("text") or "")) for item in items if item.type == "text")


def with_api_connections(agent: AgentConfig, registry: Registry, company: Any) -> tuple[AgentConfig, Registry]:
    """Additional API connections go to the agents that have the company API. An agent limited to certain paths
    was limited for the first API, so it gets none."""
    extras = company.company_api_connections
    if not extras or API_TOOL not in agent.tools or agent.permissions.company_api_paths:
        return agent, registry
    registry = registry.extended([connection_spec(item) for item in extras])
    removed = company.company_api_mode == "live" and not company.company_api_base_url.strip()  # the first one
    kept = [name for name in agent.tools if not (removed and name == API_TOOL)]
    return replace(agent, tools=[*kept, *(item.tool for item in extras)]), registry


async def visitor_records(
    session: AsyncSession, agent: AgentConfig, sources: list[str], company: Any, customer_id: str
) -> tuple[AgentConfig, list[str]]:
    """A visitor sees only the catalogs marked visible to visitors."""
    sources = [source for source in sources if source != records.SOURCE]
    folders = records.visitor_folders(records.company_catalogs(company))
    if folders and await session.get(CustomerSource, (customer_id, records.SOURCE)):
        sources.append(records.SOURCE)
        agent = replace(
            agent,
            instructions=f"{agent.instructions}\n{VISITOR_RECORDS_NOTE}",
            permissions=replace(agent.permissions, record_folders=folders),
        )
    return agent, sources


async def _open_conversation(
    session: AsyncSession,
    *,
    customer_id: str,
    agent_name: str,
    conversation_id: str | None,
    user_id: str | None,
    trigger: str,
    title: str | None,
    parent_conversation_id: str | None = None,
) -> Conversation:
    if conversation_id:
        conversation = await get_conversation(session, conversation_id)
        if (
            conversation is None
            or conversation.agent_name != agent_name
            or conversation.customer_id != customer_id
            or conversation.user_id != user_id
        ):
            raise LookupError("Conversation not found.")
        if conversation.handled_by == "closed" and trigger == "chat":
            return await create_conversation(
                session,
                customer_id=customer_id,
                agent_name=agent_name,
                user_id=user_id,
                trigger=trigger,
                title=(title or "")[:200] or None,
                parent_conversation_id=parent_conversation_id,
            )
        await touch_conversation(session, conversation, title=title)
        return conversation
    return await create_conversation(
        session,
        customer_id=customer_id,
        agent_name=agent_name,
        user_id=user_id,
        trigger=trigger,
        title=(title or "")[:200] or None,
        parent_conversation_id=parent_conversation_id,
    )


def _tool_context(
    *,
    agent: AgentConfig,
    settings: Settings,
    session: AsyncSession,
    customer_id: str,
    user_id: str | None,
    conversation_id: str,
    run_id: str,
    context: dict[str, Any],
    delegation_depth: int,
    gemini: GeminiClient,
    registry: Registry,
    agents: dict[str, AgentConfig],
    data_sources: list[str] | None = None,
    parent_conversation_id: str | None = None,
    parent_run_id: str | None = None,
) -> ToolContext:
    return ToolContext(
        agent_name=agent.name,
        customer_id=customer_id,
        user_id=user_id,
        conversation_id=conversation_id,
        run_id=run_id,
        settings=settings,
        session=session,
        permissions=agent.permissions,
        context=context,
        delegation_depth=delegation_depth,
        gemini=gemini,
        registry=registry,
        agents=agents,
        data_sources=data_sources or [],
        parent_conversation_id=parent_conversation_id,
        parent_run_id=parent_run_id,
    )


async def _write_caller(
    session: AsyncSession,
    *,
    customer_id: str,
    user_id: str | None,
    trigger: str,
    conversation: Any,
    parent_run_id: str | None,
) -> str:
    """Who is behind this run, for the company's write rules."""
    if user_id is None:
        return "visitor" if trigger == "chat" or conversation.contact_id else "automation"
    if trigger == "delegation" and parent_run_id:
        parent = await session.get(AgentRun, parent_run_id)
        trigger = parent.trigger if parent else ""
    if trigger != "chat":
        return "automation"
    user = await session.get(User, user_id)
    if user is None or not user.active or user.customer_id not in (customer_id, None):
        return "automation"
    return "staff"


async def _run_tool_calls(
    calls: list[Any],
    *,
    ctx: ToolContext,
    agent: AgentConfig,
    registry: Registry,
    settings: Settings,
) -> list[tuple[dict[str, Any], str | None, dict[str, Any], int, Any, Any, int, bool] | None]:
    """Run several delegate_to_agent calls in one step together. At most three run at once.

    A call not started because the user stopped the run is None.
    """
    delegate_at = [
        index
        for index, call in enumerate(calls)
        if str(call.content.get("name") or "") == "delegate_to_agent"
    ]
    results: list[tuple[dict[str, Any], str | None, dict[str, Any], int, Any, Any, int, bool] | None] = [None] * len(calls)

    async def run_at(index: int) -> None:
        if await _stop_requested(ctx.session, ctx.run_id):
            return
        started_at = utcnow()
        started = time.perf_counter()
        result, approval_id, clean, sent_chars, truncated_for_model = await _execute_call(
            call_content=calls[index].content,
            ctx=ctx,
            agent=agent,
            registry=registry,
            settings=settings,
        )
        results[index] = (
            result,
            approval_id,
            clean,
            int((time.perf_counter() - started) * 1000),
            started_at,
            utcnow(),
            sent_chars,
            truncated_for_model,
        )

    if len(delegate_at) >= 2:
        semaphore = asyncio.Semaphore(PARALLEL_LIMIT)

        async def run_delegate(index: int) -> None:
            async with semaphore:
                await run_at(index)

        await asyncio.gather(*(run_delegate(index) for index in delegate_at))
        for index, _call in enumerate(calls):
            if index not in delegate_at:
                await run_at(index)
    else:
        for index, _call in enumerate(calls):
            await run_at(index)
    return results


async def _execute_call(
    *,
    call_content: dict[str, Any],
    ctx: ToolContext,
    agent: AgentConfig,
    registry: Registry,
    settings: Settings,
    max_seconds: float | None = None,  # a tighter limit than the tool's own, for a caller who is waiting
) -> tuple[dict[str, Any], str | None, dict[str, Any], int, bool]:
    name = str(call_content.get("name") or "")
    raw_args = call_content.get("args") or {}
    if not isinstance(raw_args, dict):
        raw_args = {}

    def packed(result: dict, approval_id: str | None, clean: dict, before: dict | None = None) -> tuple[dict, str | None, dict, int, bool]:
        sent = len(json.dumps(result, ensure_ascii=False, default=str))
        raw = len(json.dumps(before or result, ensure_ascii=False, default=str))
        note = str(result.get("note") or "")
        truncated = sent < raw or "PARTIAL" in note or bool(result.get("truncated"))
        return result, approval_id, clean, sent, truncated

    spec = registry.get(name)
    if spec is None or name not in visible_tools(agent, ctx.data_sources, records=records_enabled(ctx.settings)):
        return packed({"error": f"Tool '{name}' is not allowed for this agent."}, None, raw_args)
    try:
        clean = dict(raw_args) if spec.external else filter_and_validate(spec.parameters, raw_args)
    except SchemaError as exc:
        return packed({"error": str(exc)}, None, raw_args)
    writes = spec.effects(clean)
    if writes and ctx.caller != "visitor" and is_read(current_company.get(), name, clean):
        writes = False  # such as a search sent as a POST
    asked = dict(clean)
    unsure, reason = False, ""
    if spec.confirm:
        unsure = clean.pop("needs_confirmation", None) is True
        reason = " ".join(str(clean.pop("reason", "") or "").split())[:200]
    decision = decide_write(current_company.get(), name, asked, ctx.caller) if writes else "auto"
    plan = None
    if writes and decision == "auto":
        plan = await prepare_change(ctx, current_company.get(), name, clean)
        if plan.error:
            return packed({"error": plan.error}, None, clean)
        if plan.match is not None and not plan.reversible:  # a mapped record that could not be read first
            decision = "approve"
    if decision == "block":
        return packed({"error": BLOCKED_MESSAGE}, None, clean)
    if decision == "approve" and writes:
        refused = await refusal(ctx, name, clean)
        if refused:
            return packed({"error": refused}, None, clean)
        if name in PANE_EDIT_TOOLS:
            if name == "excel_write":
                refused, target = await excel_pane.prepare_approval(ctx, clean)
            else:
                refused, target = await word_pane.prepare_approval(ctx, name, clean)
            if refused:
                return packed({"error": refused}, None, clean)
            clean = {**clean, **target}
        summary = summarize_action(name, clean)
        if name == "request_approval":
            summary = str(clean.get("summary") or summary)
        approval = await queue_approval(
            ctx.session,
            customer_id=ctx.customer_id,
            agent_name=agent.name,
            conversation_id=ctx.conversation_id,
            parent_conversation_id=ctx.parent_conversation_id,
            run_id=ctx.run_id,
            action=name,
            args={key: value for key, value in clean.items() if not (is_api_tool(name) and key == "summary")},
            summary=f"{summary} (Agent is unsure: {reason})" if unsure and reason else summary,
            context=ctx.context,
            user_id=ctx.user_id,
        )
        return packed(
            {
                "status": "pending_approval",
                "approval_id": approval.id,
                "summary": approval.summary,
            },
            approval.id,
            clean,
        )
    change_id = None
    if plan is not None:
        try:
            change_id = await begin_change(ctx, name, clean, plan)  # saved first: no record, no write
        except ChangeNotSaved as exc:
            return packed({"error": str(exc)}, None, clean)
    clean = with_static_body(plan, clean)
    timeout = spec.timeout or settings.tool_timeout_seconds
    if max_seconds is not None:
        timeout = min(timeout, max_seconds)
    try:
        result = await asyncio.wait_for(spec.implementation(ctx, **clean), timeout=timeout)
    except TimeoutError:
        await abandon_change(ctx, change_id)
        outcome = packed({"error": f"Tool '{name}' timed out after {timeout:g} seconds."}, None, clean)
    except Exception as exc:
        logger.info("Tool %s failed: %s", name, type(exc).__name__)
        await abandon_change(ctx, change_id)
        outcome = packed({"error": str(exc)}, None, clean)
    else:
        if not isinstance(result, dict):
            result = {"result": result}
        ceiling = settings.tool_result_max_chars
        if name in ("search_items_gmail", "list_items_gmail") and (clean.get("date_from") or clean.get("date_to")):
            ceiling = settings.tool_result_max_chars * 3
        if name.startswith("read_items"):
            ceiling = settings.tool_result_max_chars * 5 + 8000
        elif name.startswith("read_item"):
            requested = int(clean.get("max_chars") or 0)
            if clean.get("full"):
                ceiling = settings.full_read_max_chars + 4000
            elif requested > settings.tool_result_max_chars:
                ceiling = min(requested, settings.full_read_max_chars) + 4000
        if plan is not None and "error" in result:
            await abandon_change(ctx, change_id)
        if plan is not None and "error" not in result:
            if name in PANE_EDIT_TOOLS and name != "excel_write":
                result = {**result, "note": word_pane.REVIEW_NOTE}
            await record_change(ctx, name, clean, result, plan, change_id)
            if name == "excel_write":
                result = excel_pane.for_model(result)
        # A shaped tool is cut when its response is saved for the model, so here it is only redacted.
        prepared = _redact(result) if shaping_kind(name, clean, spec.external) else _prepare_result(result, ceiling)
        if plan is not None and "error" not in result:
            # The record alone reads like a request that is still open, so say that it ran.
            prepared = {**prepared, "write_status": WRITE_DONE}
        outcome = packed(prepared, None, clean, result)
    await flush_connection_events(ctx.session, ctx.settings)
    return outcome


def _for_model(
    name: str, args: dict, spec: Any, result: dict, settings: Settings, sent_chars: int, truncated: bool
) -> tuple[dict, int, bool]:
    """The copy of a tool result that goes into the model's context, with its size and whether it was cut."""
    kind = shaping_kind(name, args, bool(spec and spec.external))
    if kind is None:
        return result, sent_chars, truncated
    max_chars = settings.tool_result_max_chars
    if name == "search_items_gmail" or name == "list_items_gmail":
        if args.get("date_from") or args.get("date_to"):  # a date range is asked for to get everything in it
            max_chars *= 3
    shown, cut = shape_result(
        result,
        kind=kind,
        args=args,
        max_chars=max_chars,
        max_items=settings.tool_result_max_items,
        # A paragraph or cell is read to be edited, so only the total limit cuts its text.
        max_string=max_chars if kind in ("document", "sheet") else settings.tool_result_max_string,
    )
    return shown, len(json.dumps(shown, ensure_ascii=False, default=str)), truncated or cut


_ACTION = re.compile(
    r"\b(?:i will|i'll|let me|i'm going to|i am going to|would(?: you)? like me to)\b"
    r"(?:\s+\w+){0,6}?\s+(?P<verb>search|try|look|read|check|open|find)\b",
    re.IGNORECASE,
)


def _announced_action(reply: str) -> str | None:
    """The action the model said it would take, from the verb through the end of the sentence."""
    match = _ACTION.search(reply or "")
    if not match:
        return None
    rest = (reply or "")[match.start("verb") :]
    cut = re.search(r"[!?\n]|\.(?:\s|$)", rest)
    if cut:
        rest = rest[: cut.start()]
    action = " ".join(rest.split())
    return action or None


def _announces_action(reply: str) -> bool:
    return _announced_action(reply) is not None and not _asks_to_choose(reply)


_FILE_SIDE = re.compile(
    r"\b(?:[\w.-]+\.(?:pdf|docx?|xlsx?|txt|ipynb|csv)|pdf|docx?|google doc|resume|notebook|document|file)\b",
    re.IGNORECASE,
)


def _asks_to_choose(reply: str) -> bool:
    """The reply asks the user to pick between specific items, so it is not an offer to act."""
    text = reply or ""
    if " or " not in text.lower():
        return False
    if re.search(r"\bwhich\b", text, re.IGNORECASE):
        return True
    left, right = re.split(r"\bor\b", text, maxsplit=1, flags=re.IGNORECASE)
    return _FILE_SIDE.search(left) is not None and _FILE_SIDE.search(right) is not None


_INABILITY = re.compile(
    r"\b(?:do not have access|don't have access|dont have access|"
    r"not connected|no access|cannot access|can't access|cant access|"
    r"unable to|i cannot\b|i can't\b|i cant\b|i'm unable|i am unable|"
    r"isn't connected|is not connected|i do not have|i don't have)\b",
    re.IGNORECASE,
)
_CONDITIONAL_OFFER = re.compile(
    r"\b(?:if you (?:want|would like|need|wish)|shall I|should I|let me know if)\b",
    re.IGNORECASE,
)


def _expresses_inability(reply: str) -> bool:
    return _INABILITY.search(reply or "") is not None


def _conditional_offer(reply: str) -> bool:
    return _CONDITIONAL_OFFER.search(reply or "") is not None


def _is_offer(reply: str) -> bool:
    match = _ACTION.search(reply or "")
    if not match:
        return False
    return "would" in match.group(0).lower() and "like me to" in match.group(0).lower()


_ABSENCE = re.compile(
    r"(?:i couldn't find|i could not find|i can't\b|i cannot\b|"
    r"i don't have access|i do not have access|לא מצאתי)",
    re.IGNORECASE,
)


_BUDGET_NOTE = (
    "You have reached this run's reading budget and have no more tools. Answer the question now from what you "
    "already retrieved. If that is only part of the material, say so briefly."
)
_BUDGET_FALLBACK = (
    "This run reached its input token budget, so I stopped before reading the rest. "
    "The answer uses only the parts already retrieved."
)

_WHICH_FILE = re.compile(
    r"\b(?:which|what)\b(?:[ \t]+[\w'-]+){0,3}?[ \t]+(?:file|document|doc|notebook|spreadsheet|sheet|pdf)s?\b[^.!\n]*\?|"
    r"(?:איזה|לאיזה|באיזה)[ \t]+(?:קובץ|מסמך)[^.!\n]*\?",
    re.IGNORECASE,
)

_WEBSITE_ABSENCE = re.compile(
    r"(?:(?:don't|do not|doesn't|does not) have(?: \w+){0,3} information|no information|"
    r"(?:isn't|is not|not) (?:available )?on (?:the|our|this) (?:website|site))",
    re.IGNORECASE,
)


def _counts_as_looked(name: str) -> bool:
    """A search, list, read, find, or describe call has already looked at a source."""
    return name == "describe_source" or name.startswith(
        ("search_items", "search_knowledge", "list_items", "read_item", "find_in_item")
    )


def _claims_absence(reply: str) -> bool:
    return _ABSENCE.search(reply or "") is not None


_OUTSIDE = re.compile(
    r"(?:"
    r"\bcapabilit(?:y|ies)\b|"
    r"\bmy tools\b|"
    r"\breal-time\b|"
    r"\b(?:can(?:not|'t)|cannot) (?:help|look up)\b|"
    r"\bnot something (?:i|we) can\b"
    r")",
    re.IGNORECASE,
)


def _outside_capabilities(reply: str) -> bool:
    """The reply says this request is outside what the assistants can do."""
    return _OUTSIDE.search(reply or "") is not None


def _has_hebrew(text: str) -> bool:
    return any("\u0590" <= char <= "\u05FF" for char in text or "")


def _expanded_hebrew(result: dict) -> bool:
    if not isinstance(result, dict):
        return False
    parts: list[str] = []
    terms = result.get("expanded_terms")
    if isinstance(terms, list):
        parts.extend(str(term) for term in terms)
    elif isinstance(terms, str):
        parts.append(terms)
    for group in result.get("searches") or []:
        if isinstance(group, dict):
            parts.append(str(group.get("terms") or ""))
    return _has_hebrew(" ".join(parts))


def _search_items(result: dict) -> list | None:
    groups = result.get("searches")
    if isinstance(groups, list):
        items: list = []
        for group in groups:
            if isinstance(group, dict) and isinstance(group.get("items"), list):
                items.extend(group["items"])
        return items
    found = result.get("items")
    return found if isinstance(found, list) else None


def _search_strength(result: dict) -> str | None:
    """Weak when a search is empty or every hit is only in the full text."""
    if not isinstance(result, dict) or result.get("error"):
        return None
    items = _search_items(result)
    if not isinstance(items, list):
        return None
    if not items or all(
        isinstance(item, dict) and item.get("matched_because") == "Matched only in the full text."
        for item in items
    ):
        return "weak"
    return "strong"


def _history_size(messages: list) -> tuple[int, int]:
    chars = 0
    for message in messages:
        content = getattr(message, "content", None) or {}
        chars += len(json.dumps(content, ensure_ascii=False, default=str))
    return len(messages), chars


def _remember_read(coverage: dict[str, dict], name: str, args: dict, result: dict) -> None:
    """Record a read that stopped short of the whole file. A term search is not a partial read."""
    if not isinstance(result, dict):
        return
    label = str(name)
    if label.startswith("read_items"):
        for item in result.get("items") or []:
            if isinstance(item, dict):
                _remember_one(coverage, {}, item)
        return
    if label.startswith("read_item"):
        _remember_one(coverage, args, result)


def _remember_one(coverage: dict[str, dict], args: dict, result: dict) -> None:
    if result.get("error") or not isinstance(result.get("text"), str):
        return
    item_id = str(result.get("item_id") or (args or {}).get("item_id") or "")
    if not item_id:
        return
    start = int((args or {}).get("offset") or 0)
    end = int(result["continue_from"]) if result.get("continue_from") is not None else start + len(result["text"])
    slot = coverage.setdefault(item_id, {"name": str(result.get("name") or item_id), "ranges": [], "total": None})
    slot["name"] = str(result.get("name") or slot["name"])
    slot["ranges"].append((start, end))
    if result.get("total_characters") is not None:
        slot["total"] = int(result["total_characters"])
    elif not result.get("truncated") and start == 0:
        slot["total"] = end


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    ordered = sorted((int(start), int(end)) for start, end in ranges if int(end) > int(start))
    if not ordered:
        return []
    merged = [list(ordered[0])]
    for start, end in ordered[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def _coverage_notice(coverage: dict[str, dict]) -> str:
    lines = []
    for slot in coverage.values():
        total = slot.get("total")
        ranges = _merge_ranges(slot.get("ranges") or [])
        if total is not None and not ranges and any(end <= start for start, end in (slot.get("ranges") or [])):
            lines.append(f"Based on characters 0–0 of {int(total)} of {slot['name']}.")
            continue
        if total is None or not ranges:
            continue
        if len(ranges) == 1 and ranges[0][0] <= 0 and ranges[0][1] >= int(total):
            continue
        for start, end in ranges:
            lines.append(f"Based on characters {start}–{end} of {total} of {slot['name']}.")
    return "\n".join(lines)


def _with_coverage(reply: str, coverage: dict[str, dict]) -> str:
    notice = _coverage_notice(coverage)
    if not notice:
        return reply
    return f"{reply}\n\n{notice}".strip()


def _add_usage(
    usage: dict[str, int | None],
    calls: list[dict[str, int | None]],
    history_messages: int,
    history_chars: int,
) -> None:
    usage = usage or {}
    calls.append(
        {
            "input": usage.get("input"),
            "output": usage.get("output"),
            "thinking": usage.get("thinking"),
            "cached": usage.get("cached"),
            "history_messages": history_messages,
            "history_chars": history_chars,
        }
    )


def _shrink_items(result: dict[str, Any], max_chars: int) -> dict[str, Any]:
    """Shorten each item's text until the JSON fits. The result stays a valid object, with a PARTIAL note per item."""
    shrunk = dict(result)
    shrunk["items"] = [dict(item) if isinstance(item, dict) else item for item in result.get("items") or []]
    for _ in range(24):
        if len(json.dumps(shrunk, ensure_ascii=False, default=str)) <= max_chars:
            return shrunk
        changed = False
        for item in shrunk["items"]:
            text = item.get("text") if isinstance(item, dict) else None
            if not isinstance(text, str) or len(text) < 400:
                continue
            new_len = max(200, int(len(text) * 0.8))
            if new_len >= len(text):
                continue
            start = int(item["continue_from"]) - len(text) if item.get("continue_from") is not None else 0
            start = max(0, start)
            item["text"] = text[:new_len]
            end = start + new_len
            total = int(item.get("total_characters") or max(end, len(text) + start))
            item["truncated"] = True
            item["continue_from"] = end
            item["total_characters"] = max(total, end)
            item["note"] = (
                f"PARTIAL: read characters {start}–{end} of at least {item['total_characters']}; say so or continue"
            )
            changed = True
        if not changed:
            break
    return shrunk


def _prepare_result(result: dict[str, Any], max_chars: int) -> dict[str, Any]:
    redacted = _redact(result)
    encoded = json.dumps(redacted, ensure_ascii=False, default=str)
    if len(encoded) <= max_chars:
        return redacted
    items = redacted.get("items")
    if isinstance(items, list) and any(isinstance(item, dict) and isinstance(item.get("text"), str) for item in items):
        return _shrink_items(redacted, max_chars)
    text = redacted.get("text")
    if isinstance(text, str) and text:
        shrunk = dict(redacted)
        overhead = len(encoded) - len(text)
        keep = max(0, max_chars - overhead - 160)
        shrunk["text"] = text[:keep]
        shrunk["truncated"] = True
        start = int(shrunk.get("continue_from") or len(text)) - len(text)
        new_end = start + keep
        total = int(shrunk.get("total_characters") or new_end)
        shrunk["continue_from"] = new_end
        shrunk["total_characters"] = max(total, new_end)
        shrunk["note"] = f"PARTIAL: read characters {start}–{new_end} of at least {shrunk['total_characters']}; say so or continue"
        return shrunk
    preview = encoded[:max_chars]
    return {
        "truncated": True,
        "note": "Result truncated.",
        "preview": preview,
    }


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if str(key).lower() in SECRET_KEYS:
                cleaned[key] = "[redacted]"
            else:
                cleaned[key] = _redact(item)
        return cleaned
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _short(result: dict[str, Any]) -> str:
    text = json.dumps(result, ensure_ascii=False, default=str)
    if len(text) > 500:
        return text[:500] + "..."
    return text


async def _visible(session: AsyncSession, conversation_id: str, run_id: str, reply: str) -> None:
    """A reply that includes a line added by the runner. Stored as the answer, not a notice."""
    reply = strip_reply(reply)
    await add_message(
        session,
        conversation_id=conversation_id,
        run_id=run_id,
        role="model",
        type="text",
        content={"text": reply},
    )


def remember_ids(found: set[str], payload: Any) -> None:
    if isinstance(payload, dict):
        item_id = str(payload.get("item_id") or "")
        if len(item_id) >= 8:
            found.add(item_id)
        for value in payload.values():
            remember_ids(found, value)
    elif isinstance(payload, list):
        for value in payload:
            remember_ids(found, value)
    elif isinstance(payload, str):
        found.update(_DRIVE_ID.findall(payload))
        found.update(_MADE_UP_ID.findall(payload))


def _texting(text: str) -> str:
    """Drop the period that ends a line, as in texting. An ellipsis stays."""
    return re.sub(r"(?<!\.)\.[ \t\r]*$", "", text, flags=re.MULTILINE).strip()


def strip_reply(text: str) -> str:
    """Remove internal item ids and Drive-style ids from a reply the user will see."""
    cleaned = text or ""
    known = _reply_ids.get() or set()
    for item_id in sorted((item for item in known if len(item) >= 8), key=len, reverse=True):
        cleaned = cleaned.replace(item_id, "")
    cleaned = _MADE_UP_ID.sub("", cleaned)
    cleaned = _DRIVE_ID.sub("", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r" *\n *", "\n", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    return cleaned.strip()


async def _say(session: AsyncSession, conversation_id: str, run_id: str, reply: str) -> None:
    reply = strip_reply(reply)
    await add_message(
        session,
        conversation_id=conversation_id,
        run_id=run_id,
        role="model",
        type="notice",
        content={"text": reply},
    )


async def _safe_note(session: AsyncSession, conversation_id: str, run_id: str, reply: str) -> None:
    try:
        await add_message(
            session,
            conversation_id=conversation_id,
            run_id=run_id,
            role="model",
            type="text",
            content={"text": reply},
        )
    except Exception:
        logger.exception("Could not store the failure message")
