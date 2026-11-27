"""One runner for every agent. The model loop, the database, and tool gating live here."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.approvals import queue_approval, summarize_action
from app.core.context_builder import build_system_instruction, load_notes
from app.core.registry import Registry
from app.knowledge.access import declarations_for, effective_sources, visible_tools
from app.core.schema_validate import SchemaError, filter_and_validate
from app.core.types import AgentConfig, RunResult, StepSummary, ToolContext
from app.db.models import Conversation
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
) -> RunResult:
    text = (message if trigger == "chat" else task) or ""
    text = text.strip()
    if not text:
        raise ValueError("A message or task is required.")

    conversation = await _open_conversation(
        session,
        customer_id=customer_id,
        agent_name=agent.name,
        conversation_id=conversation_id,
        user_id=user_id,
        trigger=trigger,
        title=text if trigger == "chat" else None,
    )
    conversation_token = conversation_id_var.set(conversation.id)
    run = await create_run(
        session,
        customer_id=customer_id,
        agent_name=agent.name,
        conversation_id=conversation.id,
        trigger=trigger,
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
        type="text",
        content=content,
    )

    sources = await effective_sources(
        session,
        customer_id=customer_id,
        user_id=user_id,
        agent=agent,
    )
    tool_names = visible_tools(agent, sources)
    pending: list[str] = []
    steps: list[StepSummary] = []
    input_tokens = 0
    output_tokens = 0
    saw_usage = False
    reply = ""
    status = "completed"
    error: str | None = None

    try:
        for _ in range(agent.max_steps):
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
            system_instruction = build_system_instruction(agent, settings, notes)
            contents = to_gemini_contents(trimmed)
            response = await gemini.generate(
                model=agent.model or settings.gemini_model,
                system_instruction=system_instruction,
                contents=contents,
                declarations=declarations_for(registry, tool_names, sources),
                temperature=None,
            )
            prompt_tokens, candidate_tokens = token_usage(response)
            if prompt_tokens is not None:
                input_tokens += prompt_tokens
                saw_usage = True
            if candidate_tokens is not None:
                output_tokens += candidate_tokens
                saw_usage = True

            neutral = from_gemini_response(response)
            if not neutral:
                reply = "The model returned an empty response."
                await add_message(
                    session,
                    conversation_id=conversation.id,
                    run_id=run.id,
                    role="model",
                    type="text",
                    content={"text": reply},
                )
                break

            for item in neutral:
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
                    settings=settings,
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
                )
                for call in calls:
                    result, approval_id, clean_args = await _execute_call(
                        call_content=call.content,
                        ctx=ctx,
                        agent=agent,
                        registry=registry,
                        settings=settings,
                    )
                    if approval_id:
                        pending.append(approval_id)
                    elif result.get("status") == "pending_approval" and result.get("approval_id"):
                        pending.append(str(result["approval_id"]))
                    steps.append(
                        StepSummary(
                            name=str(call.content.get("name") or ""),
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
                continue

            texts = [item.content.get("text") or "" for item in neutral if item.type == "text"]
            reply = "\n".join(part for part in texts if part).strip()
            break
        else:
            status = "max_steps_exceeded"
            reply = (
                "I stopped because I reached the maximum number of steps "
                f"({agent.max_steps}). Ask me to continue if you still need a result."
            )
            await add_message(
                session,
                conversation_id=conversation.id,
                run_id=run.id,
                role="model",
                type="text",
                content={"text": reply},
            )
    except GeminiNotConfigured as exc:
        status = "failed"
        error = str(exc)
        reply = "The language model is not configured. Set GEMINI_API_KEY and try again."
        await _safe_note(session, conversation.id, run.id, reply)
    except Exception as exc:
        logger.exception("Run failed")
        status = "failed"
        error = str(exc)
        reply = f"I could not complete this request. {exc}"
        await _safe_note(session, conversation.id, run.id, reply)
    finally:
        await finish_run(
            session,
            run,
            status=status,
            steps=len(steps),
            input_tokens=input_tokens if saw_usage else None,
            output_tokens=output_tokens if saw_usage else None,
            error=error,
        )
        logger.info("Run finished status=%s steps=%s", status, len(steps))
        run_id_var.reset(run_token)
        conversation_id_var.reset(conversation_token)
    return RunResult(
        conversation_id=conversation.id,
        run_id=run.id,
        reply=reply,
        steps=steps,
        pending_approvals=pending,
        status=status,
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
        await touch_conversation(session, conversation, title=title)
        return conversation
    return await create_conversation(
        session,
        customer_id=customer_id,
        agent_name=agent_name,
        user_id=user_id,
        trigger=trigger,
        title=(title or "")[:200] or None,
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
    )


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
    if spec is None or name not in visible_tools(agent, ctx.data_sources):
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
        return {"error": f"Tool '{name}' timed out after {timeout:g} seconds."}, None, clean
    except Exception as exc:
        logger.info("Tool %s failed: %s", name, type(exc).__name__)
        return {"error": str(exc)}, None, clean
    if not isinstance(result, dict):
        result = {"result": result}
    return _prepare_result(result, settings.tool_result_max_chars), None, clean


def _prepare_result(result: dict[str, Any], max_chars: int) -> dict[str, Any]:
    redacted = _redact(result)
    encoded = json.dumps(redacted, ensure_ascii=False, default=str)
    if len(encoded) <= max_chars:
        return redacted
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
