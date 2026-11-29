"""Build a Markdown review from stored run logs.

Runs recorded before these tables existed still export their messages.
New runs include every Gemini call, tool summary, and runner decision.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.run_log import costs_by_model
from app.db.models import (
    AgentRun,
    Conversation,
    CustomerConfig,
    GeminiCall,
    Message,
    PromptVersion,
    RunEvent,
    SourceItem,
    SourceSync,
    ToolCallRecord,
)
from app.db.session import make_engine, make_session_factory


def _show(value: datetime | None, zone: ZoneInfo) -> str:
    if value is None:
        return "unknown"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S %Z")


def _money(value: float | None) -> str:
    if value is None:
        return "unknown"
    return f"${value:.8f}"


async def export_review(
    session: AsyncSession,
    *,
    customer_id: str,
    titles: list[str] | None = None,
    conversation_ids: list[str] | None = None,
    timezone_name: str = "UTC",
) -> str:
    zone = ZoneInfo(timezone_name or "UTC")
    conversations = await _conversations(
        session,
        customer_id=customer_id,
        titles=titles or [],
        conversation_ids=conversation_ids or [],
    )
    lines = [
        f"Review — company {customer_id}",
        f"Times are shown in {timezone_name or 'UTC'}. Stored timestamps are UTC.",
        "",
    ]
    totals = {"input": 0, "output": 0, "thinking": 0, "cached": 0, "cost": 0.0, "turns": 0, "known_cost": True}
    best: tuple[float, str] | None = None
    lines.append("## Overview")
    lines.append("")
    lines.append("| title | start | turns | runs | tool calls | find_in_item | input | output | thinking | cached | cost | model duration |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    blocks: list[str] = []
    for conversation in conversations:
        runs = list(
            (
                await session.execute(
                    select(AgentRun).where(AgentRun.conversation_id == conversation.id).order_by(AgentRun.started_at)
                )
            ).scalars().all()
        )
        messages = list(
            (
                await session.execute(
                    select(Message).where(Message.conversation_id == conversation.id).order_by(Message.seq)
                )
            ).scalars().all()
        )
        tool_n = 0
        find_n = 0
        incoming = outgoing = thinking = cached = 0
        cost = 0.0
        cost_known = True
        duration = 0
        for run in runs:
            calls = await _calls(session, run.id)
            tools = await _tools(session, run.id)
            tool_n += len(tools)
            find_n += sum(1 for tool in tools if tool.name.startswith("find_in_item"))
            if calls and all(call.input_tokens is not None for call in calls):
                incoming += sum(int(call.input_tokens or 0) for call in calls)
                outgoing += sum(int(call.output_tokens or 0) for call in calls)
                thinking += sum(int(call.thinking_tokens or 0) for call in calls)
                cached += sum(int(call.cached_tokens or 0) for call in calls)
            elif run.input_tokens is not None:
                incoming += int(run.input_tokens or 0)
                outgoing += int(run.output_tokens or 0)
                thinking += int(run.thinking_tokens or 0)
                cached += int(run.cached_tokens or 0)
            if calls and all(call.cost is not None for call in calls):
                run_cost = float(sum(call.cost or 0 for call in calls))
                cost += run_cost
                if best is None or run_cost > best[0]:
                    best = (run_cost, f"{conversation.title or conversation.id} run {run.id}")
            else:
                cost_known = False
            duration += int(run.model_duration_ms or 0)
        totals["input"] += incoming
        totals["output"] += outgoing
        totals["thinking"] += thinking
        totals["cached"] += cached
        totals["turns"] += len(runs)
        if cost_known:
            totals["cost"] += cost
        else:
            totals["known_cost"] = False
        lines.append(
            f"| {conversation.title or ''} | {_show(conversation.created_at, zone)} | {len(runs)} | {len(runs)} | {tool_n} | {find_n} | {incoming} | {outgoing} | {thinking} | {cached} | {_money(cost) if cost_known else 'unknown'} | {duration} ms |"
        )
        blocks.append(await _thread(session, conversation, runs, messages, zone))
    lines.append("")
    lines.extend(blocks)
    lines.append("## Data sources")
    lines.append("")
    lines.append("| source | catalog | analyzed | skipped | failed | sync status | started | finished | processed | failed count |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    syncs = list((await session.execute(select(SourceSync).where(SourceSync.customer_id == customer_id))).scalars().all())
    for sync in syncs:
        items = list(
            (
                await session.execute(
                    select(SourceItem).where(SourceItem.customer_id == customer_id, SourceItem.source == sync.source)
                )
            ).scalars().all()
        )
        analyzed = sum(1 for item in items if item.analysis_status == "analyzed" or (item.analysis_status is None and item.content_hash))
        skipped = sum(1 for item in items if item.analysis_status == "skipped")
        failed = sum(1 for item in items if item.analysis_status == "failed")
        lines.append(
            f"| {sync.source} | {len(items)} | {analyzed} | {skipped} | {failed} | {sync.status} | {_show(sync.started_at, zone)} | {_show(sync.finished_at, zone)} | {sync.processed} | {sync.failed} |"
        )
    lines.append("")
    lines.append("## Totals")
    lines.append("")
    lines.append(
        f"Turns {totals['turns']}. Input {totals['input']}, output {totals['output']}, thinking {totals['thinking']}, cached {totals['cached']}."
    )
    lines.append(f"Cost {_money(totals['cost']) if totals['known_cost'] else 'unknown'}.")
    if best:
        lines.append(f"Most expensive run: {best[1]}, {_money(best[0])}.")
    return "\n".join(lines) + "\n"


async def _conversations(session, *, customer_id: str, titles: list[str], conversation_ids: list[str]) -> list[Conversation]:
    stmt = select(Conversation).where(Conversation.customer_id == customer_id)
    if conversation_ids:
        stmt = stmt.where(Conversation.id.in_(conversation_ids))
    elif titles:
        stmt = stmt.where(Conversation.title.in_(titles))
    rows = list((await session.execute(stmt.order_by(Conversation.created_at))).scalars().all())
    if titles and not conversation_ids:
        chosen: list[Conversation] = []
        for title in titles:
            matches = [row for row in rows if row.title == title]
            if matches:
                chosen.append(matches[-1])
        return chosen
    return rows


async def _calls(session, run_id: str) -> list[GeminiCall]:
    return list(
        (await session.execute(select(GeminiCall).where(GeminiCall.run_id == run_id).order_by(GeminiCall.call_number))).scalars().all()
    )


async def _tools(session, run_id: str) -> list[ToolCallRecord]:
    return list(
        (await session.execute(select(ToolCallRecord).where(ToolCallRecord.run_id == run_id).order_by(ToolCallRecord.started_at))).scalars().all()
    )


async def _thread(session, conversation: Conversation, runs: list[AgentRun], messages: list[Message], zone: ZoneInfo) -> str:
    lines = ["", f"## {conversation.title or conversation.id}", ""]
    by_run: dict[str, list[Message]] = {}
    for message in messages:
        by_run.setdefault(message.run_id or "", []).append(message)
    for index, run in enumerate(runs, 1):
        calls = await _calls(session, run.id)
        tools = await _tools(session, run.id)
        events = list(
            (
                await session.execute(select(RunEvent).where(RunEvent.run_id == run.id).order_by(RunEvent.seq))
            ).scalars().all()
        )
        run_messages = by_run.get(run.id, [])
        user = next((message for message in run_messages if message.role == "user"), None)
        visible = [message for message in run_messages if message.role == "model" and message.type in {"text", "notice"}]
        lines.append(f"### Turn {index}")
        lines.append("")
        lines.append(f"Run {run.id}. Started {_show(run.started_at, zone)}. Finished {_show(run.finished_at, zone)}.")
        lines.append(f"Status {run.status}. Error {run.error or 'none'}. Parent run {run.parent_run_id or 'none'}.")
        lines.append(f"Cost {_money(run.cost)}. Model duration {run.model_duration_ms if run.model_duration_ms is not None else 'unknown'} ms.")
        priced = costs_by_model(calls)
        if priced:
            parts = [
                f"{item['model']} {'missing' if item['cost'] is None else _money(item['cost'])}"
                for item in priced
            ]
            lines.append("Cost by model: " + ", ".join(parts) + ".")
        else:
            lines.append("Cost by model: none.")
        lines.append("")
        lines.append("User message:")
        lines.append("")
        lines.append(str((user.content or {}).get("text") or "") if user else "")
        lines.append("")
        lines.append("Reply:")
        lines.append("")
        if visible:
            for message in visible:
                lines.append(f"type: {message.type}")
                lines.append(str((message.content or {}).get("text") or ""))
        else:
            lines.append("")
        lines.append("")
        lines.append("Runner decisions:")
        lines.append("")
        if events:
            for event in events:
                lines.append(f"- {event.kind}: {json.dumps(event.detail, ensure_ascii=False)}")
        elif not calls:
            lines.append("- detailed log not stored (run predates review logging)")
        else:
            lines.append("- none")
        lines.append("")
        lines.append("Tool calls:")
        lines.append("")
        if not tools and not calls:
            lines.append("See stored messages; this run has no tool-call log.")
        for tool in tools:
            lines.append(f"- {tool.name} {tool.duration_ms} ms, {_show(tool.started_at, zone)} to {_show(tool.finished_at, zone)}")
            lines.append(f"  arguments: {json.dumps(tool.arguments, ensure_ascii=False)}")
            if tool.error:
                lines.append(f"  error: {tool.error}")
            lines.append(f"  summary: {json.dumps(tool.summary, ensure_ascii=False)}")
            lines.append(f"  result characters: {tool.result_chars}. Truncated before the model: {tool.truncated_before_model}.")
        lines.append("")
        lines.append("Gemini calls:")
        lines.append("")
        for call in calls:
            temperature = "not sent" if call.temperature is None else call.temperature
            thinking = "not sent" if call.thinking_budget is None else call.thinking_budget
            lines.append(
                f"- call {call.call_number} {call.model} {_show(call.started_at, zone)}–{_show(call.finished_at, zone)} {call.duration_ms} ms"
            )
            lines.append(
                f"  temperature {temperature}; thinking budget {thinking}; tool mode {call.tool_mode}"
            )
            lines.append(
                f"  tokens input {call.input_tokens if call.input_tokens is not None else 'unknown'}, output {call.output_tokens if call.output_tokens is not None else 'unknown'}, thinking {call.thinking_tokens if call.thinking_tokens is not None else 'unknown'}, cached {call.cached_tokens if call.cached_tokens is not None else 'unknown'}"
            )
            lines.append(f"  cost {_money(call.cost)}")
            lines.append(
                f"  sections instructions {call.instructions_chars}, person {call.person_chars}, clock {call.clock_chars}, rules {call.rules_chars}, data sources {call.data_sources_chars}, notes {call.notes_chars}, page context {call.page_context_chars}"
            )
            lines.append(
                f"  history messages {call.history_messages}, characters {call.history_chars}; compacted tool results {call.compacted_results}; full tool results {call.full_results}"
            )
            stored = call.compacted_history
            if stored is None:
                lines.append("  compacted history: not stored")
            elif not str(stored).strip():
                lines.append("  compacted history: none")
            else:
                lines.append("  compacted history:")
                for line in str(stored).splitlines():
                    lines.append(f"    {line}")
            lines.append(f"  tools: {', '.join(call.tool_names or [])}")
            lines.append(f"  rules {call.rules_hash} instructions {call.instructions_hash}")
            lines.append(f"  response {call.response_kind}; finish {call.finish_reason}; safety {call.safety or 'none'}")
            lines.append(f"  system note: {call.system_note or 'none'}; trigger: {call.trigger or 'none'}")
        if calls:
            version_ids = set()
            for call in calls:
                version_ids.add(call.rules_hash)
                version_ids.add(call.instructions_hash)
                for item in call.tool_hashes or []:
                    if isinstance(item, dict) and item.get("hash"):
                        version_ids.add(item["hash"])
            versions = list(
                (await session.execute(select(PromptVersion).where(PromptVersion.content_hash.in_(version_ids)))).scalars().all()
            )
            lines.append("")
            lines.append("Prompt versions:")
            lines.append("")
            for version in versions:
                if version.kind == "tool":
                    body = version.body or {}
                    lines.append(f"- {version.kind} {version.name} {version.content_hash}")
                    lines.append(f"  {body.get('description') or ''}")
                elif version.kind == "rules":
                    lines.append(f"- rules {version.content_hash}")
                    lines.append(str((version.body or {}).get("text") or ""))
                else:
                    lines.append(f"- {version.kind} {version.name} {version.content_hash}")
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Export a review of stored office conversations.")
    parser.add_argument("--customer", default="gil_test")
    parser.add_argument("--title", action="append", default=[])
    parser.add_argument("--conversation", action="append", default=[])
    parser.add_argument("--timezone", default="")
    args = parser.parse_args()
    asyncio.run(_cli(args.customer, args.title, args.conversation, args.timezone))


async def _cli(customer_id: str, titles: list[str], conversation_ids: list[str], timezone_name: str) -> None:
    settings = get_settings()
    engine = make_engine(settings)
    factory = make_session_factory(engine)
    async with factory() as session:
        config = await session.get(CustomerConfig, customer_id)
        zone = timezone_name or (config.timezone if config and config.timezone else "") or settings.timezone
        text = await export_review(
            session,
            customer_id=customer_id,
            titles=titles,
            conversation_ids=conversation_ids,
            timezone_name=zone,
        )
    await engine.dispose()
    print(text)


if __name__ == "__main__":
    main()
