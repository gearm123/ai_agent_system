"""One runner for every agent. The model loop, the database, and tool gating live here."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.approvals import queue_approval, summarize_action
from app.core.context_builder import build_system_instruction, insert_data_sources, load_notes, section_sizes
from app.core.handoff import (
    HANDOFF_REPLY,
    message_asks_for_a_person,
    notify_waiting_staff,
    pass_to_team,
)
from app.core.registry import Registry
from app.companies import current_company, load_company, overlay
from app.companies.events import flush_connection_events
from app.knowledge.access import declarations_for, effective_sources, records_enabled, visible_tools
from app.knowledge.catalog import sources_section
from app.tools.delegation import PARALLEL_LIMIT, prepare_delegate_declarations
from app.core.schema_validate import SchemaError, filter_and_validate
from app.core.types import AgentConfig, RunResult, StepSummary, ToolContext
from app.db.models import Conversation, User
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
from app.llm.history import from_gemini_response, to_gemini_contents, token_usage, trim_history
from app.tools.input_documents import prepare_documents
from app.logging_config import conversation_id_var, run_id_var

logger = logging.getLogger(__name__)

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
) -> RunResult:
    text = (message if trigger in {"chat", "event"} else task) or ""
    text = text.strip()
    if not text:
        raise ValueError("A message or task is required.")
    if trigger == "delegation":
        agent = replace(agent, tools=[name for name in agent.tools if name != "delegate_to_agent"])

    conversation = await _open_conversation(
        session,
        customer_id=customer_id,
        agent_name=agent.name,
        conversation_id=conversation_id,
        user_id=user_id,
        trigger=trigger,
        title=text if trigger in {"chat", "delegation"} else None,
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
    logger.info("Run started trigger=%s agent=%s", trigger, agent.name)

    content: dict[str, Any] = {"text": text}
    attached = prepare_documents(documents, max_chars=settings.tool_result_max_chars)
    if attached:
        content["documents"] = attached
    await add_message(
        session,
        conversation_id=conversation.id,
        run_id=run.id,
        role="user",
        type="text" if trigger in {"chat", "delegation"} else "event",
        content=content,
    )

    sources = await effective_sources(
        session,
        customer_id=customer_id,
        user_id=user_id,
        agent=agent,
    )
    company = await load_company(session, settings, customer_id)
    bound = overlay(settings, company)
    company_token = current_company.set(company)
    tool_names = visible_tools(agent, sources, records=records_enabled(bound))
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
    status = "completed"
    error: str | None = None
    prompt_snapshot = None
    speaker = ""
    speaker_role = ""
    if user_id:
        person = await session.get(User, user_id)
        if person is not None and person.name:
            speaker = person.name.strip()
            speaker_role = (person.role or "").strip()

    try:
        if conversation.handled_by == "human":
            await notify_waiting_staff(session, conversation, text, bound)
            status = "with_human"
        elif trigger == "chat" and message_asks_for_a_person(text):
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
        else:
            tool_errors = 0
            for _ in range(agent.max_steps):
                if input_tokens >= bound.input_token_budget:
                    reply = (
                        "This run reached its input token budget, so I stopped before reading the rest. "
                        "The answer uses only the parts already retrieved."
                    )
                    await _say(session, conversation.id, run.id, reply)
                    break
                history = await list_messages(session, conversation.id)
                trimmed = trim_history(history, settings.history_message_limit)
                notes = await load_notes(
                    session,
                    customer_id=customer_id,
                    agent_name=agent.name,
                    user_id=user_id,
                    message=text,
                    limit=settings.memory_note_limit,
                )
                system_instruction = insert_data_sources(
                    build_system_instruction(
                        agent,
                        bound,
                        notes,
                        user_name=speaker,
                        user_role=speaker_role,
                        sources=sources,
                        tool_names=tool_names,
                    ),
                    await sources_section(
                        session,
                        agent=agent,
                        customer_id=customer_id,
                        sources=sources,
                        context=context or {},
                    ),
                )
                contents = to_gemini_contents(trimmed)
                declarations = await prepare_delegate_declarations(
                    session,
                    declarations_for(registry, tool_names, sources),
                    customer_id=customer_id,
                    user_id=user_id,
                    agents=agents,
                )
                if bound.debug_prompts:
                    sizes = section_sizes(system_instruction)
                    sizes["history_messages"] = len(trimmed)
                    prompt_snapshot = {
                        "system_instruction": system_instruction,
                        "tools": [spec.name for spec in declarations],
                        "sections": sizes,
                    }
                response = await gemini.generate(
                    model=agent.model or settings.gemini_model,
                    system_instruction=system_instruction,
                    contents=contents,
                    declarations=declarations,
                    temperature=None,
                )
                _add_usage(token_usage(response), call_usage)
                neutral = from_gemini_response(response)
                if not neutral:
                    response = await gemini.generate(
                        model=agent.model or settings.gemini_model,
                        system_instruction=system_instruction,
                        contents=contents,
                        declarations=declarations,
                        temperature=None,
                    )
                    _add_usage(token_usage(response), call_usage)
                    neutral = from_gemini_response(response)
                if call_usage:
                    saw_usage = True
                    input_tokens = sum(item["input"] or 0 for item in call_usage)
                    output_tokens = sum(item["output"] or 0 for item in call_usage)
                    thinking_tokens = sum(item["thinking"] or 0 for item in call_usage)
                    cached_tokens = sum(item["cached"] or 0 for item in call_usage)
                if not neutral:
                    reply = "I could not produce a reply for this request. Please try again."
                    await _say(session, conversation.id, run.id, reply)
                    break

                for item in neutral:
                    if item.type == "text" and not str(item.content.get("text") or "").strip():
                        continue
                    await add_message(
                        session,
                        conversation_id=conversation.id,
                        run_id=run.id,
                        role=item.role,
                        type=item.type,
                        content=item.content,
                    )

                calls = [item for item in neutral if item.type == "function_call"]
                if calls:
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
                    handed_off = False
                    outcomes = await _run_tool_calls(
                        calls,
                        ctx=ctx,
                        agent=agent,
                        registry=registry,
                        settings=settings,
                    )
                    for call, (result, approval_id, clean_args) in zip(calls, outcomes, strict=True):
                        call_name = str(call.content.get("name") or "")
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
                                "result": result,
                            },
                        )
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
                        reply = HANDOFF_REPLY
                        status = "with_human"
                        await _say(session, conversation.id, run.id, reply)
                        break
                    continue

                texts = [item.content.get("text") or "" for item in neutral if item.type == "text"]
                reply = "\n".join(part for part in texts if part).strip()
                if not reply:
                    reply = "I could not produce a reply for this request. Please try again."
                    await _say(session, conversation.id, run.id, reply)
                break
            else:
                if trigger == "delegation":
                    status = "step_limit"
                    error = "the assistant reached its step limit"
                else:
                    await pass_to_team(
                        session,
                        conversation,
                        reason="the assistant reached its step limit",
                        summary=text,
                        settings=bound,
                        run_id=run.id,
                    )
                    reply = HANDOFF_REPLY
                    status = "with_human"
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
        await finish_run(
            session,
            run,
            status=status,
            steps=len(steps),
            input_tokens=input_tokens if saw_usage else None,
            output_tokens=output_tokens if saw_usage else None,
            thinking_tokens=thinking_tokens if saw_usage else None,
            cached_tokens=cached_tokens if saw_usage else None,
            call_usage=call_usage if saw_usage else None,
            error=error,
            prompt_snapshot=prompt_snapshot,
        )
        logger.info("Run finished status=%s steps=%s", status, len(steps))
        current_company.reset(company_token)
        run_id_var.reset(run_token)
        conversation_id_var.reset(conversation_token)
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


async def _run_tool_calls(
    calls: list[Any],
    *,
    ctx: ToolContext,
    agent: AgentConfig,
    registry: Registry,
    settings: Settings,
) -> list[tuple[dict[str, Any], str | None, dict[str, Any]]]:
    """Run several delegate_to_agent calls in one step together. At most three run at once."""
    delegate_at = [
        index
        for index, call in enumerate(calls)
        if str(call.content.get("name") or "") == "delegate_to_agent"
    ]
    results: list[tuple[dict[str, Any], str | None, dict[str, Any]] | None] = [None] * len(calls)

    async def run_at(index: int) -> None:
        results[index] = await _execute_call(
            call_content=calls[index].content,
            ctx=ctx,
            agent=agent,
            registry=registry,
            settings=settings,
        )

    if len(delegate_at) >= 2:
        semaphore = asyncio.Semaphore(PARALLEL_LIMIT)

        async def run_delegate(index: int) -> None:
            async with semaphore:
                await run_at(index)

        await asyncio.gather(*(run_delegate(index) for index in delegate_at))
        for index, _call in enumerate(calls):
            if results[index] is None:
                await run_at(index)
    else:
        for index, _call in enumerate(calls):
            await run_at(index)
    return [item for item in results if item is not None]


async def _execute_call(
    *,
    call_content: dict[str, Any],
    ctx: ToolContext,
    agent: AgentConfig,
    registry: Registry,
    settings: Settings,
) -> tuple[dict[str, Any], str | None, dict[str, Any]]:
    name = str(call_content.get("name") or "")
    raw_args = call_content.get("args") or {}
    if not isinstance(raw_args, dict):
        raw_args = {}
    spec = registry.get(name)
    if spec is None or name not in visible_tools(agent, ctx.data_sources, records=records_enabled(ctx.settings)):
        return {"error": f"Tool '{name}' is not allowed for this agent."}, None, raw_args
    try:
        clean = filter_and_validate(spec.parameters, raw_args)
    except SchemaError as exc:
        return {"error": str(exc)}, None, raw_args
    if spec.effects(clean):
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
            args=clean,
            summary=summary,
            context=ctx.context,
            user_id=ctx.user_id,
        )
        return (
            {
                "status": "pending_approval",
                "approval_id": approval.id,
                "summary": approval.summary,
            },
            approval.id,
            clean,
        )
    timeout = spec.timeout or settings.tool_timeout_seconds
    try:
        result = await asyncio.wait_for(spec.implementation(ctx, **clean), timeout=timeout)
    except TimeoutError:
        outcome = ({"error": f"Tool '{name}' timed out after {timeout:g} seconds."}, None, clean)
    except Exception as exc:
        logger.info("Tool %s failed: %s", name, type(exc).__name__)
        outcome = ({"error": str(exc)}, None, clean)
    else:
        if not isinstance(result, dict):
            result = {"result": result}
        outcome = (_prepare_result(result, settings.tool_result_max_chars), None, clean)
    await flush_connection_events(ctx.session, ctx.settings)
    return outcome


def _add_usage(usage: dict[str, int | None], calls: list[dict[str, int | None]]) -> None:
    if not usage:
        return
    calls.append(
        {
            "input": usage.get("input"),
            "output": usage.get("output"),
            "thinking": usage.get("thinking"),
            "cached": usage.get("cached"),
        }
    )


def _prepare_result(result: dict[str, Any], max_chars: int) -> dict[str, Any]:
    redacted = _redact(result)
    encoded = json.dumps(redacted, ensure_ascii=False, default=str)
    if len(encoded) <= max_chars:
        return redacted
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


async def _say(session: AsyncSession, conversation_id: str, run_id: str, reply: str) -> None:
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
