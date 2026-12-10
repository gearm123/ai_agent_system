"""Persist enough of each run to reconstruct it later.

Prices live in model_prices. Prompt text lives once per version. A Gemini call
stores hashes, token counts, and the runner note that was added to that call.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies import current_company
from app.config import Settings, get_settings
from app.db.models import (
    GeminiCall,
    ModelPrice,
    PromptVersion,
    RunEvent,
    ToolCallRecord,
    utcnow,
)

# Per million tokens: (input, cached input, output), by the date the price starts in Asia/Jerusalem.
# Cached is a tenth of input, matching the published ratio used for these models.
# Embeddings bill input only. Output is not charged. Cached input is not published, so it follows the tenth-of-input ratio.
# A call is priced by the date it started, so a later change leaves earlier costs as they were.
PRICE_SCHEDULE: dict[str, list[tuple[str, float, float, float]]] = {
    "gemini-2.5-flash": [("2000-01-01", 0.30, 0.03, 2.50)],
    "gemini-3.8-flash": [
        ("2000-01-01", 0.75, 0.075, 3.75),
        ("2027-01-01", 1.50, 0.15, 7.50),
    ],
    "gemini-3.1-pro-preview": [("2000-01-01", 2.00, 0.20, 12.00)],  # prompts up to 200K tokens
    "gemini-2.5-flash-lite": [("2000-01-01", 0.10, 0.01, 0.40)],
    "gemini-3.5-flash-lite": [("2000-01-01", 0.30, 0.03, 2.50)],
    "gemini-4-carbon": [("2000-01-01", 4.00, 0.20, 20.00)],
    "gemini-embedding-001": [("2000-01-01", 0.15, 0.015, 0.0)],
    "gemini-4-live": [("2000-01-01", 0.75, 0.075, 4.50)],  # text tokens; audio is in LIVE_AUDIO_PRICES
}
# Per million audio tokens of a Live model: (input, output).
LIVE_AUDIO_PRICES: dict[str, tuple[float, float]] = {"gemini-4-live": (3.00, 12.00)}
# The only models a company can choose for its agents. Each must have a price above.
SELECTABLE_MODELS = ("gemini-2.5-flash", "gemini-3.8-flash", "gemini-4-carbon", "gemini-3.1-pro-preview")
DEFAULT_MODEL = "gemini-2.5-flash"
PRICE_ZONE = ZoneInfo("Asia/Jerusalem")


def _price_date(at: datetime | None) -> str:
    moment = at or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(PRICE_ZONE).date().isoformat()


def _override(model: str) -> tuple[float, float, float] | None:
    """MODEL_PRICES_JSON: {"model": {"input": 1, "cached": 0.1, "output": 5}}. Cached defaults to a tenth of input."""
    try:
        data = json.loads(get_settings().model_prices_json or "{}")
        row = data.get(model) if isinstance(data, dict) else None
        if not isinstance(row, dict):
            return None
        incoming = float(row["input"])
        return incoming, float(row.get("cached", incoming / 10)), float(row["output"])
    except (ValueError, KeyError, TypeError):
        return None


def model_choices() -> list[dict]:
    """The selectable models with today's price per million tokens."""
    rows = []
    for name in SELECTABLE_MODELS:
        incoming, cached, outgoing = scheduled_price(name) or (0.0, 0.0, 0.0)
        rows.append({"id": name, "input": incoming, "cached": cached, "output": outgoing})
    return rows


def scheduled_price(model: str, at: datetime | None = None) -> tuple[float, float, float] | None:
    """(input, cached, output) per million tokens for a model on a date: the env override, else the schedule."""
    override = _override(model)
    if override is not None:
        return override
    steps = PRICE_SCHEDULE.get(model)
    if not steps:
        return None
    day = _price_date(at)
    current = steps[0]
    for step in steps:
        if step[0] <= day:
            current = step
    return current[1], current[2], current[3]


_SECRET = re.compile(
    r"(?i)(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|secret|authorization|bearer)"
    r"\s*[:=]\s*\S+"
    r"|AIza[0-9A-Za-z\-_]{20,}"
    r"|ya29\.[0-9A-Za-z\-_]+"
)


def redact(text: str, extra: list[str] | None = None) -> str:
    """Replace tokens, passwords, and API keys before a prompt body is stored."""
    cleaned = _SECRET.sub(_mask, text or "")
    for secret in extra or []:
        if secret and len(secret) >= 8:
            cleaned = cleaned.replace(secret, "[redacted]")
    return cleaned


def _mask(match: re.Match[str]) -> str:
    text = match.group(0)
    if re.search(r"[:=]", text):
        head = re.split(r"[:=]", text, maxsplit=1)[0]
        return f"{head}=[redacted]"
    return "[redacted]"


def logged_tokens(response: Any) -> dict[str, int | None]:
    """Token counts. A missing field on a real usage object is 0. No usage object is unknown."""
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return {"input": None, "output": None, "thinking": None, "cached": None}

    def number(name: str) -> int:
        value = getattr(usage, name, None)
        return 0 if value is None else int(value)

    return {
        "input": number("prompt_token_count"),
        "output": number("candidates_token_count"),
        "thinking": number("thoughts_token_count"),
        "cached": number("cached_content_token_count"),
    }


def response_facts(response: Any, neutral: list[Any]) -> tuple[str, str, list[str]]:
    """Kind of response, finish reason, and any safety or block flags."""
    has_calls = any(getattr(item, "type", None) == "function_call" for item in neutral)
    has_aside = any(getattr(item, "type", None) == "aside" for item in neutral)
    has_text = any(getattr(item, "type", None) == "text" for item in neutral)
    if has_calls and (has_aside or has_text):
        kind = "combination"
    elif has_calls:
        kind = "function calls"
    elif has_aside:
        kind = "aside"
    elif has_text:
        kind = "text"
    else:
        kind = "empty"
    finish = "not returned"
    candidates = getattr(response, "candidates", None) or []
    if candidates:
        raw = getattr(candidates[0], "finish_reason", None)
        if raw not in (None, ""):
            finish = str(getattr(raw, "name", raw))
    flags: list[str] = []
    feedback = getattr(response, "prompt_feedback", None)
    if feedback is not None:
        block = getattr(feedback, "block_reason", None)
        if block not in (None, "", 0):
            flags.append(str(getattr(block, "name", block)))
    if candidates:
        ratings = getattr(candidates[0], "safety_ratings", None) or []
        for rating in ratings:
            blocked = getattr(rating, "blocked", None)
            if blocked:
                category = getattr(rating, "category", "")
                flags.append(str(getattr(category, "name", category) or "blocked"))
    return kind, finish, flags


def costs_by_model(calls: list) -> list[dict]:
    """One row per model in a run. Cost is missing when any of that model's calls has no price."""
    buckets: dict[str, dict] = {}
    for call in calls:
        name = str(getattr(call, "model", "") or "")
        row = buckets.setdefault(
            name,
            {
                "model": name,
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "thinking_tokens": 0,
                "cached_tokens": 0,
                "cost": 0.0,
                "cost_known": True,
            },
        )
        row["calls"] += 1
        if getattr(call, "cost", None) is None or getattr(call, "input_tokens", None) is None:
            row["cost_known"] = False
            continue
        row["input_tokens"] += int(call.input_tokens or 0)
        row["output_tokens"] += int(call.output_tokens or 0)
        row["thinking_tokens"] += int(call.thinking_tokens or 0)
        row["cached_tokens"] += int(call.cached_tokens or 0)
        row["cost"] += float(call.cost or 0)
    listed = []
    for row in buckets.values():
        listed.append(
            {
                "model": row["model"],
                "calls": row["calls"],
                "input_tokens": row["input_tokens"],
                "output_tokens": row["output_tokens"],
                "thinking_tokens": row["thinking_tokens"],
                "cached_tokens": row["cached_tokens"],
                "cost": None if not row["cost_known"] else round(row["cost"], 6),
            }
        )
    return listed


def call_cost(tokens: dict[str, int | None], price: ModelPrice | None) -> float | None:
    if price is None or any(tokens.get(key) is None for key in ("input", "output", "thinking", "cached")):
        return None
    incoming = int(tokens["input"])
    cached = int(tokens["cached"])
    outgoing = int(tokens["output"]) + int(tokens["thinking"])
    return (
        (incoming - cached) * price.input_per_million / 1_000_000
        + cached * price.cached_per_million / 1_000_000
        + outgoing * price.output_per_million / 1_000_000
    )


def live_cost(model: str, tokens: dict[str, int], at: datetime | None = None) -> float | None:
    """A Live call: audio tokens at the audio price, everything else (and thinking) at the text price.
    MODEL_PRICES_JSON may give "audio_input" and "audio_output". None when either price is unknown."""
    text = scheduled_price(model, at)
    audio = LIVE_AUDIO_PRICES.get(model)
    try:
        row = json.loads(get_settings().model_prices_json or "{}").get(model) or {}
        if "audio_input" in row or "audio_output" in row:
            audio = (float(row["audio_input"]), float(row["audio_output"]))
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    if text is None or audio is None:
        return None
    heard, said = tokens.get("audio_input", 0), tokens.get("audio_output", 0)
    return (
        (tokens.get("input", 0) - heard) * text[0]
        + heard * audio[0]
        + (tokens.get("output", 0) - said + tokens.get("thinking", 0)) * text[2]
        + said * audio[1]
    ) / 1_000_000


def _digest(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def ensure_prices(session: AsyncSession) -> None:
    """Keep the model_prices table showing today's price for each known model."""
    rows = {row.model: row for row in (await session.execute(select(ModelPrice))).scalars().all()}
    for model in PRICE_SCHEDULE:
        incoming, cached, outgoing = scheduled_price(model)  # type: ignore[misc]
        row = rows.get(model)
        if row is None:
            session.add(
                ModelPrice(model=model, input_per_million=incoming, cached_per_million=cached, output_per_million=outgoing)
            )
        elif (row.input_per_million, row.cached_per_million, row.output_per_million) != (incoming, cached, outgoing):
            row.input_per_million, row.cached_per_million, row.output_per_million = incoming, cached, outgoing
            row.updated_at = utcnow()


async def price_for(session: AsyncSession, model: str, at: datetime | None = None) -> ModelPrice | None:
    """The price on the day of a call. Known models follow the schedule and env overrides; others use their table row."""
    await ensure_prices(session)
    found = scheduled_price(model, at)
    if found is not None:
        return ModelPrice(model=model, input_per_million=found[0], cached_per_million=found[1], output_per_million=found[2])
    return await session.get(ModelPrice, model)


async def ensure_version(session: AsyncSession, *, kind: str, name: str, body: dict) -> str:
    payload = {"kind": kind, "name": name, "body": body}
    digest = _digest(payload)
    if await session.get(PromptVersion, digest) is None:
        session.add(PromptVersion(content_hash=digest, kind=kind, name=name, body=body))
    return digest


def request_document(
    *,
    settings: Settings,
    model: str,
    temperature: float | None,
    thinking_budget: int | None,
    tool_mode: str,
    system_instruction: str,
    declarations: list[Any],
    contents: list[Any],
) -> dict | None:
    if not settings.log_full_prompts:
        return None
    secrets = [settings.gemini_api_key, settings.api_key, settings.company_api_token]
    company = current_company.get()
    secrets += [item.token for item in (company.company_api_connections if company else [])]
    return {
        "model": model,
        "temperature": temperature,
        "thinking_budget": thinking_budget,
        "tool_mode": tool_mode,
        "system_instruction": redact(system_instruction, secrets),
        "tools": [
            {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.parameters,
            }
            for spec in declarations
        ],
        "contents": json.loads(redact(json.dumps(_plain_contents(contents), ensure_ascii=False, default=str), secrets)),
    }


def _plain_contents(contents: list[Any]) -> list[dict]:
    plain: list[dict] = []
    for content in contents or []:
        role = getattr(content, "role", None) or (content.get("role") if isinstance(content, dict) else "")
        parts = getattr(content, "parts", None)
        if parts is None and isinstance(content, dict):
            parts = content.get("parts") or []
        stored: list[dict] = []
        for part in parts or []:
            text = getattr(part, "text", None)
            if text is None and isinstance(part, dict):
                text = part.get("text")
            if text:
                stored.append({"text": text})
                continue
            call = getattr(part, "function_call", None)
            if call is not None:
                stored.append({"function_call": {"name": str(getattr(call, "name", "") or ""), "args": dict(getattr(call, "args", None) or {})}})
                continue
            response = getattr(part, "function_response", None)
            if response is not None:
                stored.append({"function_response": {"name": str(getattr(response, "name", "") or "")}})
        plain.append({"role": str(role or ""), "parts": stored})
    return plain


async def next_call_number(session: AsyncSession, run_id: str) -> int:
    current = await session.scalar(
        select(func.max(GeminiCall.call_number)).where(GeminiCall.run_id == run_id)
    )
    return int(current or 0) + 1


async def record_gemini_call(
    session: AsyncSession,
    *,
    run_id: str,
    conversation_id: str,
    call_number: int,
    started_at: datetime,
    finished_at: datetime,
    duration_ms: int,
    model: str,
    temperature: float | None,
    thinking_budget: int | None,
    tokens: dict[str, int | None],
    sections: dict[str, int],
    history: dict[str, Any],
    tool_names: list[str],
    rules_text: str,
    instructions_text: str,
    declarations: list[Any],
    note_ids: list[str],
    response_kind: str,
    finish_reason: str,
    safety: list[str],
    system_note: str,
    trigger: str | None,
    request_body: dict | None,
) -> GeminiCall:
    rules_hash = await ensure_version(session, kind="rules", name="shared", body={"text": rules_text})
    instructions_hash = await ensure_version(
        session, kind="instructions", name="agent", body={"text": instructions_text}
    )
    tool_hashes = []
    for spec in declarations:
        digest = await ensure_version(
            session,
            kind="tool",
            name=spec.name,
            body={"description": spec.description, "parameters": spec.parameters},
        )
        tool_hashes.append({"name": spec.name, "hash": digest})
    price = await price_for(session, model, started_at)
    row = GeminiCall(
        run_id=run_id,
        conversation_id=conversation_id,
        call_number=call_number,
        started_at=started_at,
        finished_at=finished_at,
        duration_ms=duration_ms,
        model=model,
        temperature=temperature,
        thinking_budget=thinking_budget,
        tool_mode="automatic_function_calling_disabled",
        input_tokens=tokens.get("input"),
        output_tokens=tokens.get("output"),
        thinking_tokens=tokens.get("thinking"),
        cached_tokens=tokens.get("cached"),
        instructions_chars=int(sections.get("instructions") or 0),
        person_chars=int(sections.get("person") or 0),
        clock_chars=int(sections.get("clock") or 0),
        rules_chars=int(sections.get("rules") or 0),
        data_sources_chars=int(sections.get("data_sources") or 0),
        notes_chars=int(sections.get("notes") or 0),
        page_context_chars=int(sections.get("page_context") or 0),
        history_messages=int(history.get("history_messages") or 0),
        history_chars=int(history.get("history_chars") or 0),
        compacted_results=int(history.get("compacted_results") or 0),
        full_results=int(history.get("full_results") or 0),
        compacted_history=str(history.get("compacted_text") or ""),
        tool_names=list(tool_names),
        rules_hash=rules_hash,
        instructions_hash=instructions_hash,
        tool_hashes=tool_hashes,
        note_ids=list(note_ids),
        response_kind=response_kind,
        finish_reason=finish_reason or "not returned",
        safety=list(safety),
        system_note=system_note or "",
        trigger=trigger,
        cost=call_cost(tokens, price),
        request_body=request_body,
    )
    session.add(row)
    await session.flush()
    await session.commit()
    return row


async def record_expansion_call(
    session: AsyncSession,
    *,
    run_id: str,
    conversation_id: str,
    model: str,
    query: str,
    response: Any,
    error: str,
    started_at: datetime,
    duration_ms: int,
) -> GeminiCall:
    """The Flash-Lite term call is a Gemini call too, so it gets its own row."""
    tokens = (
        logged_tokens(response)
        if response is not None
        else {"input": None, "output": None, "thinking": None, "cached": None}
    )
    return await record_gemini_call(
        session,
        run_id=run_id,
        conversation_id=conversation_id,
        call_number=await next_call_number(session, run_id),
        started_at=started_at,
        finished_at=utcnow(),
        duration_ms=duration_ms,
        model=model,
        temperature=0,
        thinking_budget=None,
        tokens=tokens,
        sections={"instructions": 0},
        history={
            "history_messages": 1,
            "history_chars": len(query or ""),
            "compacted_results": 0,
            "full_results": 0,
            "compacted_text": "",
        },
        tool_names=[],
        rules_text="",
        instructions_text=query or "",
        declarations=[],
        note_ids=[],
        response_kind="error" if error else "text",
        finish_reason=(error or "not returned")[:80],
        safety=[],
        system_note="",
        trigger="query_expansion",
        request_body=None,
    )


async def record_tool_call(
    session: AsyncSession,
    *,
    run_id: str,
    conversation_id: str,
    gemini_call_number: int,
    name: str,
    started_at: datetime,
    finished_at: datetime,
    duration_ms: int,
    arguments: dict,
    result: dict,
    result_chars: int,
    truncated_before_model: bool,
) -> ToolCallRecord:
    error = str(result.get("error")) if isinstance(result, dict) and result.get("error") else None
    row = ToolCallRecord(
        run_id=run_id,
        conversation_id=conversation_id,
        gemini_call_number=gemini_call_number,
        name=name,
        started_at=started_at,
        finished_at=finished_at,
        duration_ms=duration_ms,
        arguments=arguments or {},
        error=error,
        summary=summarize_tool(name, arguments or {}, result if isinstance(result, dict) else {}),
        result_chars=result_chars,
        truncated_before_model=truncated_before_model,
    )
    session.add(row)
    await session.flush()
    return row


async def record_event(
    session: AsyncSession,
    *,
    run_id: str,
    conversation_id: str,
    seq: int,
    kind: str,
    detail: dict,
) -> None:
    session.add(
        RunEvent(
            run_id=run_id,
            conversation_id=conversation_id,
            seq=seq,
            kind=kind,
            detail=detail,
            created_at=utcnow(),
        )
    )
    await session.flush()


def summarize_tool(name: str, arguments: dict, result: dict) -> dict:
    """One shape for search, find, and read results."""
    if result.get("error"):
        return {"error": str(result.get("error"))}
    if name.startswith(("search_items", "search_knowledge", "list_items")):
        return _search_summary(arguments, result)
    if name.startswith("find_in_item"):
        return _find_summary(arguments, result)
    if name.startswith("read_items"):
        return _reads_summary(result)
    if name.startswith("read_item"):
        return _read_summary(result)
    return {"keys": sorted(result.keys())}


def _has_hebrew(text: str) -> bool:
    return any("\u0590" <= char <= "\u05FF" for char in text or "")


def _why(value: str | None) -> str:
    text = value or ""
    if "name" in text.lower() and "full text" not in text.lower():
        return "name"
    if "summary" in text.lower():
        return "summary"
    if "catalog" in text.lower():
        return "catalog"
    if "full text" in text.lower():
        return "full text"
    return text or "not returned"


def _item_brief(item: dict) -> dict:
    return {
        "name": item.get("name") or "",
        "date": item.get("date") or "",
        "folder": item.get("parent") or "",
        "matched": _why(item.get("matched_because")),
    }


def _search_summary(arguments: dict, result: dict) -> dict:
    expansion = result.get("expanded_query") or result.get("expansion") or result.get("expanded_terms") or []
    if isinstance(expansion, str):
        expansion = [expansion]
    groups = result.get("searches")
    if isinstance(groups, list) and groups:
        sets = []
        for group in groups:
            if not isinstance(group, dict):
                continue
            found = group.get("items") if isinstance(group.get("items"), list) else []
            sets.append(
                {
                    "terms": group.get("terms") or "",
                    "count": len(found),
                    "items": [_item_brief(item) for item in found if isinstance(item, dict)],
                    "notes": [str(group["note"])] if group.get("note") else [],
                }
            )
        return {
            "count": sum(item["count"] for item in sets),
            "sets": sets,
            "items": [item for group in sets for item in group["items"]],
            "notes": [],
            "hebrew_query": _has_hebrew(str(arguments.get("query") or ""))
            or any(_has_hebrew(str(group.get("terms") or "")) for group in groups if isinstance(group, dict)),
            "expansion": list(expansion),
        }
    items = result.get("items") if isinstance(result.get("items"), list) else []
    return {
        "count": len(items),
        "items": [_item_brief(item) for item in items if isinstance(item, dict)],
        "notes": [str(result["note"])] if result.get("note") else [],
        "hebrew_query": _has_hebrew(str(arguments.get("query") or "")),
        "expansion": list(expansion),
    }


def _find_summary(arguments: dict, result: dict) -> dict:
    matches = result.get("matches") if isinstance(result.get("matches"), list) else []
    lines = [match.get("line") for match in matches if isinstance(match, dict)]
    total = result.get("total_characters")
    return {
        "terms": str(arguments.get("query") or result.get("query") or ""),
        "matches": len(matches),
        "lines": lines,
        "total_characters": total,
    }


def _read_summary(result: dict) -> dict:
    text = result.get("text") if isinstance(result.get("text"), str) else ""
    note = str(result.get("note") or "")
    truncated = "PARTIAL" in note or bool(result.get("truncated")) or result.get("continue_from") is not None
    total = result.get("total_characters")
    if total is None and not truncated:
        total = len(text)
    if truncated and result.get("continue_from") is not None:
        end = int(result["continue_from"])
        start = int(result.get("offset") or 0)
    elif total is not None:
        start, end = 0, int(total)
    else:
        start, end = 0, len(text)
    return {
        "name": result.get("name") or "",
        "start": start,
        "end": end,
        "total_characters": total,
        "truncated": truncated,
        "continue_from": result.get("continue_from"),
    }


def _reads_summary(result: dict) -> dict:
    items = result.get("items") if isinstance(result.get("items"), list) else []
    return {"items": [_read_summary(item) if isinstance(item, dict) else {} for item in items]}


async def apply_call_totals(session: AsyncSession, run) -> None:
    """Fill the run totals from its gemini_calls rows."""
    rows = list(
        (await session.execute(select(GeminiCall).where(GeminiCall.run_id == run.id).order_by(GeminiCall.call_number))).scalars().all()
    )
    if not rows:
        return
    run.model_duration_ms = sum(int(row.duration_ms or 0) for row in rows)
    if all(row.input_tokens is not None for row in rows):
        run.input_tokens = sum(int(row.input_tokens or 0) for row in rows)
        run.output_tokens = sum(int(row.output_tokens or 0) for row in rows)
        run.thinking_tokens = sum(int(row.thinking_tokens or 0) for row in rows)
        run.cached_tokens = sum(int(row.cached_tokens or 0) for row in rows)
    if all(row.cost is not None for row in rows):
        run.cost = float(sum(row.cost or 0 for row in rows))


async def purge_review_logs(session: AsyncSession, settings: Settings) -> None:
    """Drop detailed rows after the retention window, and prompt bodies sooner."""
    now = datetime.now(timezone.utc)
    detail_cutoff = now - timedelta(days=max(1, settings.review_log_days))
    body_cutoff = now - timedelta(days=max(1, settings.full_prompt_days))
    await session.execute(update(GeminiCall).where(GeminiCall.started_at < body_cutoff).values(request_body=None))
    await session.execute(delete(GeminiCall).where(GeminiCall.started_at < detail_cutoff))
    await session.execute(delete(ToolCallRecord).where(ToolCallRecord.started_at < detail_cutoff))
    await session.execute(delete(RunEvent).where(RunEvent.created_at < detail_cutoff))
    await session.commit()
