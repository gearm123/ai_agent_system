"""The change log: what each executed write changed, and whether it can be undone."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any

from sqlalchemy import or_, select

from app.connectors import get_company_api
from app.connectors.api_connections import API_TOOL, connection_settings, find_connection, is_api_tool, load_connections
from app.core.client_actions import PANE_EDIT_TOOLS
from app.core.permissions import path_allowed
from app.core.types import ToolContext
from app.core.write_paths import EXCEL_WRITE_TOOLS, GOOGLE_WRITE_TOOLS, OUTLOOK_WRITE_TOOLS, WORD_WRITE_TOOLS, PathMatch, WritePath, clean_path, fill, match_write, read_path, sent_fields, wrap_body
from app.db.models import AgentRun, ChangeRecord, CustomerConfig, Message
from app.db.repositories import add_message

logger = logging.getLogger(__name__)
_NUMERIC = re.compile(r"-?[0-9]+(\.[0-9]+)?")

_HIDDEN = ("password", "token", "secret", "api_key", "authorization")


@dataclass
class ChangePlan:
    match: PathMatch | None = None
    before: Any = None
    reversible: bool = False
    error: str | None = None  # why the write must not run


def with_static_body(plan: ChangePlan | None, args: dict[str, Any]) -> dict[str, Any]:
    """The arguments to execute: the body is wrapped and given the mapping's static fields."""
    rule = plan.match.rule if plan and plan.match else None
    if rule is None or not (rule.static_body or rule.body_root):
        return args
    body = {**wrap_body(rule, args.get("body") or {}), **(rule.static_body or {})}
    return {**args, "body": body} if body else args


async def refusal(ctx: ToolContext, tool: str, args: dict[str, Any]) -> str | None:
    """Why an Excel or Word write could not run now, so that no approval is asked for it. Nothing is changed."""
    try:
        if is_api_tool(tool) and "query" in args and "method" not in args:  # a GraphQL connection
            from app.companies import current_company
            from app.connectors.graphql import refusal_for

            return refusal_for(current_company.get(), tool, args)
        if tool == "send_sms":
            from app.tools import sms

            return await sms.refusal(ctx, args)
        if tool in EXCEL_WRITE_TOOLS:
            from app.core import excel_changes

            return await excel_changes.refusal(ctx, tool, args)
        if tool in WORD_WRITE_TOOLS:
            from app.tools import word

            return await word.refusal(ctx, tool, args)
    except TimeoutError:
        return "The file could not be checked in time, so nothing was queued. Try again."
    return None


async def prepare_change(ctx: ToolContext, company: Any, tool: str, args: dict[str, Any]) -> ChangePlan:
    """Run before a write. For an update this reads the record as it is now."""
    if tool in EXCEL_WRITE_TOOLS:
        from app.core import excel_changes

        return await excel_changes.prepare(ctx, tool, args)
    if tool in WORD_WRITE_TOOLS:
        from app.core import word_changes

        return await word_changes.prepare(ctx, tool, args)
    match = match_write(company, tool, args)
    if match is None:
        return ChangePlan()
    if match.rule.delete:  # a create: reversible once the response gives the new id
        return ChangePlan(match=match, reversible=True)
    read = read_path(match.rule, match.values, sent_fields(match.rule, args.get("body")))
    connection = find_connection(company, tool)
    if connection is not None:
        ctx = replace(ctx, settings=connection_settings(ctx.settings, connection))
    if not read or not path_allowed(ctx, str(args.get("path") or "")) or not path_allowed(ctx, clean_path(read)):
        return ChangePlan(match=match)
    try:
        found = await asyncio.wait_for(
            get_company_api(ctx.settings).request("GET", read), timeout=ctx.settings.tool_timeout_seconds
        )
    except Exception as exc:
        logger.info("Snapshot before a write failed: %s", type(exc).__name__)
        return ChangePlan(match=match)
    if not found or (isinstance(found, dict) and "error" in found) or not _has_root(match.rule, found):
        return ChangePlan(match=match)
    sent = sent_fields(match.rule, args.get("body"))
    readable = not _unreadable(found, match.rule, sent, match.rule.method)
    return ChangePlan(match=match, before=found, reversible=readable)


def _new_id(response: Any, name: str) -> str | None:
    if not isinstance(response, dict):
        return None
    nested = [item for item in response.values() if isinstance(item, dict)]
    places = [response, response.get("data"), nested[0] if len(nested) == 1 else None]
    for place in places:
        if not isinstance(place, dict):
            continue
        value = place.get(name, place.get("id"))
        if isinstance(value, (str, int)) and re.fullmatch(r"[\w.:-]+", str(value)) and ".." not in str(value):
            return str(value)
    return None


def _undo(plan: ChangePlan, args: dict[str, Any], response: Any) -> tuple[str | None, str | None]:
    """The method and path that would reverse this write."""
    if not plan.reversible or plan.match is None:
        return None, None
    template = plan.match.rule.delete
    if not template:
        return plan.match.rule.method, clean_path(str(args.get("path") or ""))
    values = dict(plan.match.values)
    for name in re.findall(r"\{(\w+)\}", template):
        if name not in values:
            found = _new_id(response, name)
            if found is None:
                return None, None
            values[name] = found
    return "DELETE", fill(template, values)


class ChangeNotSaved(RuntimeError):
    """The change record could not be saved, so a write that can be undone must not run."""


NOT_SAVED = (
    "The change could not be recorded, so it was not made and nothing was changed. "
    "Tell the user it failed and to try again; if it keeps happening, ask an admin to check the server log."
)


def _graphql_call(tool: str, args: dict[str, Any]) -> bool:
    return is_api_tool(tool) and "query" in args and "method" not in args


def _target(tool: str, args: dict[str, Any], response: Any, plan: ChangePlan) -> str:
    if _graphql_call(tool, args):
        from app.connectors.graphql import mutation_fields

        target = ", ".join(mutation_fields(args.get("query")))
    elif is_api_tool(tool):
        target = args.get("path")
    else:
        target = args.get("to") or args.get("file_id") or args.get("name") or args.get("title") or args.get("event_id") or args.get("subject") or args.get("message_id")
    if tool in EXCEL_WRITE_TOOLS:
        from app.core import excel_changes

        target = excel_changes.target(args, response, plan.before)
    if tool == "excel_write":
        from app.tools import excel_pane

        title = (response or {}).get("title") or args.get("_title") or "Excel workbook"
        target = f"{str(title)[:200]} · {excel_pane.where(response or args)}"
    elif tool in PANE_EDIT_TOOLS:
        from app.tools import word_pane

        title = (response or {}).get("title") or args.get("_title") or "Word document"
        target = f"{str(title)[:200]} · {word_pane.where(tool, args)}"
    if tool in WORD_WRITE_TOOLS:
        from app.core import word_changes

        target = word_changes.target(args, response, plan.before)
    if "__" in tool:  # a connected (MCP) tool: its arguments say what it touched
        shown = {key: value for key, value in args.items() if not any(word in key.lower() for word in _HIDDEN)}
        target = json.dumps(shown, ensure_ascii=False, default=str)[:200]
    return str(target or "")


def _row_fields(tool: str, args: dict[str, Any], response: Any, plan: ChangePlan) -> dict[str, Any]:
    api = is_api_tool(tool)
    undo_method, undo_path = _undo(plan, args, response)
    if tool in EXCEL_WRITE_TOOLS:
        from app.core import excel_changes

        undo_method, undo_path = excel_changes.undo(plan, response)
    if tool in WORD_WRITE_TOOLS:
        from app.core import word_changes

        undo_method, undo_path = word_changes.undo(plan, response)
    graphql = _graphql_call(tool, args)  # never undone automatically: it has no mapping
    fields = dict(
        tool=tool,
        method=("MUTATION" if graphql else str(args.get("method") or "").upper()) if api else None,
        path=_target(tool, args, response, plan),
        request_body=({"query": args.get("query"), "variables": args.get("variables")} if graphql else args.get("body")) if api else args,
        before=plan.before,
        after=response,
        reversible=undo_path is not None,
        revert_method=undo_method,
        revert_path=undo_path,
    )
    if tool == "excel_write":
        from app.tools import excel_pane

        fields.update(excel_pane.record_fields(response))
    return fields


async def warn_chat(ctx: ToolContext, text: str) -> None:
    """A visible line in the chat. Never raises: it is already reporting a failure."""
    try:
        await add_message(ctx.session, conversation_id=ctx.conversation_id, run_id=ctx.run_id or None, role="model", type="notice", content={"text": text})
    except Exception:
        logger.exception("Could not post a warning to the chat")


async def begin_change(ctx: ToolContext, tool: str, args: dict[str, Any], plan: ChangePlan) -> str | None:
    """Before a write that can be undone: save the record with its before-snapshot. Raises ChangeNotSaved."""
    if not plan.reversible:
        return None
    try:
        row = ChangeRecord(
            company_id=ctx.customer_id, run_id=ctx.run_id or None, conversation_id=ctx.conversation_id,
            **{**_row_fields(tool, args, None, plan), "reversible": False, "revert_method": None, "revert_path": None},
            status="pending",
        )
        async with ctx.session.begin_nested():  # a failed insert rolls back only itself
            ctx.session.add(row)
        await ctx.session.commit()
        return row.id
    except Exception as exc:
        logger.exception("Could not save the change record before tool %s, so it did not run", tool)
        await warn_chat(ctx, f"Warning: a {tool} change was not made because it could not be recorded. Nothing was changed.")
        raise ChangeNotSaved(NOT_SAVED) from exc


async def abandon_change(ctx: ToolContext, change_id: str | None) -> None:
    """The write did not happen, so its pending record goes."""
    if not change_id:
        return
    try:
        row = await ctx.session.get(ChangeRecord, change_id)
        if row is not None:
            await ctx.session.delete(row)
            await ctx.session.commit()
    except Exception:
        logger.exception("Could not remove the pending change record %s", change_id)
        await ctx.session.rollback()


async def record_change(
    ctx: ToolContext, tool: str, args: dict[str, Any], response: Any, plan: ChangePlan, change_id: str | None = None
) -> str | None:
    """Complete the record of a write that ran: the record saved before it, or a new one. A failure here is
    logged as an error and shown in the chat, because the write already happened."""
    try:
        fields = _row_fields(tool, args, response, plan)
        row = await ctx.session.get(ChangeRecord, change_id) if change_id else None
        if row is not None:
            for key, value in fields.items():
                setattr(row, key, value)
            row.status = "applied"
        else:
            row = ChangeRecord(company_id=ctx.customer_id, run_id=ctx.run_id or None, conversation_id=ctx.conversation_id, **fields)
            async with ctx.session.begin_nested():  # a failure must not undo the rest of the run
                ctx.session.add(row)
        await ctx.session.commit()
        await _emit_change(ctx.session, row, "change.applied")
        return row.id
    except Exception:
        logger.error("Could not record a change for tool %s after it ran", tool, exc_info=True)
        await warn_chat(ctx, f"Warning: {tool} ran, but the change could not be recorded in the change history. It may not be possible to review or undo it.")
        return None


async def _emit_change(session, row: ChangeRecord, event: str) -> None:
    from app.core.webhooks import emit

    await emit(session, row.company_id, event, {
        "change_id": row.id,
        "tool": row.tool,
        "status": row.status,
        "conversation_id": row.conversation_id,
        "link": "/app/admin/changes",
    })


def _short(value: Any) -> str:
    text = " ".join(str("empty" if value in (None, "") else value).split())
    return text if len(text) <= 60 else text[:57] + "..."


def _singular(word: str) -> str:
    """'activities' reads as 'activity' and 'addresses' as 'address'; 'status' stays."""
    low = word.lower()
    if low.endswith("ies") and len(low) > 4 and low not in ("movies", "series"):
        return word[:-3] + "y"
    if low.endswith(("sses", "xes", "ches", "shes", "statuses", "bonuses", "campuses", "aliases")):
        return word[:-2]
    if low.endswith(("ss", "us", "is", "series")) or not low.endswith("s"):
        return word
    return word[:-1] or word


def _subject(path: str) -> str:
    """'/leads/212' reads as 'lead 212'."""
    parts = [part for part in clean_path(path).split("/") if part]
    if not parts:
        return "record"
    at = next((index for index in range(len(parts) - 1, -1, -1) if any(ch.isdigit() for ch in parts[index])), None)
    if at is None or at == 0:
        return _singular(parts[-1])
    name = f"{_singular(parts[at - 1])} {parts[at]}"
    return " ".join([name, *parts[at + 1:]])


def _fields(record: Any, wanted: dict) -> dict:
    """The record itself when the API wraps it, as in {"lead": {...}}."""
    if not isinstance(record, dict):
        return {}
    if set(wanted) & set(record):
        return record
    nested = [item for item in record.values() if isinstance(item, dict)]
    return nested[0] if len(nested) == 1 else record


def _has_root(rule: WritePath, response: Any) -> bool:
    root = rule.read_root or rule.body_root
    return not root or (isinstance(response, dict) and isinstance(response.get(root), dict))


def _rule(row: ChangeRecord, company: Any) -> WritePath | None:
    match = match_write(company, row.tool, {"method": row.method, "path": row.path, "body": row.request_body})
    return match.rule if match else None


def _sent(row: ChangeRecord, rule: WritePath | None) -> dict:
    """The fields this write set out to change, with numbers for the scaled ones."""
    sent = sent_fields(rule, row.request_body)
    for name, item in ((rule.field_map if rule else None) or {}).items():
        if item.scale and name in sent and _number(sent[name]) is not None:
            sent[name] = _number(sent[name])
    return sent


def _number(value: Any) -> int | float | None:
    """A number, or a string that plainly spells one such as "28900" or "289.00"; otherwise nothing."""
    if isinstance(value, str):
        if not _NUMERIC.fullmatch(value.strip()):
            return None
        value = float(value) if "." in value else int(value)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def _unscale(value: Any, scale: float | None) -> Any:
    number = _number(value) if scale else None
    if number is None:
        return value
    result = number / scale
    return int(result) if result.is_integer() else result


def _unreadable(response: Any, rule: WritePath, sent: dict, method: str) -> list[str]:
    """Scaled fields the write touches that the record does not hold as numbers, so cannot be put back."""
    view = _view(response, rule, sent)
    return [
        name for name, item in (rule.field_map or {}).items()
        if item.scale and (name in sent or (method == "PUT" and name in view)) and _number(view.get(name)) is None
    ]


def _view(response: Any, rule: WritePath | None, sent: dict) -> dict:
    """The record in a response, with its fields named and scaled as a write sends them."""
    mapped = (rule.field_map if rule else None) or {}
    if rule and rule.read_root and _has_root(rule, response):
        record = response[rule.read_root]
    elif rule and rule.body_root and _has_root(rule, response):  # the id stays beside the wrapped fields
        record = {**({"id": response["id"]} if "id" in response else {}), **response[rule.body_root]}
    else:
        record = _fields(response, {**sent, **{item.field: None for item in mapped.values()}})
    found = {name: item for name, item in mapped.items() if item.field in record}
    read_names = {item.field for item in found.values()}
    view = {key: value for key, value in record.items() if key not in read_names}
    view.update({name: _unscale(record[item.field], item.scale) for name, item in found.items()})
    return view


def summarize_change(row: ChangeRecord, company: Any = None) -> str:
    sent = row.request_body if isinstance(row.request_body, dict) else {}
    if row.tool == "email_send":
        return _short(f"email sent to {sent.get('to')}: {sent.get('subject')}")
    if row.tool == "excel_write" and isinstance(row.before, dict):
        from app.core import excel_changes

        return excel_changes.summary(row)
    if row.tool in PANE_EDIT_TOOLS and row.tool != "excel_write":
        from app.tools import word_pane

        return f"{_short(row.path)} — {word_pane.REVIEW_NOTE}"
    if row.tool in WORD_WRITE_TOOLS:
        from app.core import word_changes

        return word_changes.summary(row)
    if row.tool in OUTLOOK_WRITE_TOOLS or row.tool in GOOGLE_WRITE_TOOLS:
        label = next(text for ending, text in (
            ("_send_email", "email sent to"), ("_create_draft", "email draft for"),
            ("_reply_email", "reply sent to message"), ("_create_event", "calendar event created:"),
            ("_update_event", "calendar event updated:"), ("_cancel_event", "calendar event cancelled:"),
        ) if row.tool.endswith(ending))
        return _short(f"{label} {row.path}" + (f": {sent['subject']}" if sent.get("subject") and "to" in sent else ""))
    if row.tool in EXCEL_WRITE_TOOLS and isinstance(row.before, dict):
        from app.core import excel_changes

        return excel_changes.summary(row)
    if "__" in row.tool:
        return _short(f"{row.tool.replace('__', ': ')} {row.path}")
    if not is_api_tool(row.tool):
        return _short(f"{row.tool.replace('_', ' ')}: {row.path}")
    connection = find_connection(company, row.tool)
    prefix = f"{connection.name} · " if connection else ""
    return prefix + _api_summary(row, company)


def _api_summary(row: ChangeRecord, company: Any) -> str:
    sent = row.request_body if isinstance(row.request_body, dict) else {}
    if row.method == "MUTATION":  # GraphQL
        return f"mutation {row.path} (cannot be undone automatically)"
    if row.revert_method == "DELETE" and row.revert_path:
        return f"{_subject(row.revert_path)}: created"
    subject = _subject(row.path)
    if row.method == "DELETE":
        return f"{subject}: deleted"
    rule = _rule(row, company)
    sent = _sent(row, rule)
    old = _view(row.before, rule, sent)
    changes = []
    for key, value in sent.items():
        if key in old and old[key] == value:
            continue
        if any(word in str(key).lower() for word in _HIDDEN):
            changes.append(f"{key} changed")
        elif key in old:
            changes.append(f"{key} {_short(old[key])} → {_short(value)}")
        else:
            changes.append(f"{key} set to {_short(value)}")
    if not changes:
        return f"{subject}: {row.method} sent"
    more = f", +{len(changes) - 4} more" if len(changes) > 4 else ""
    return f"{subject}: {', '.join(changes[:4])}{more}"


async def _call(settings: Any, method: str, path: str, body: dict | None = None) -> tuple[Any, str]:
    """The response, or why the call did not work."""
    try:
        response = await asyncio.wait_for(
            get_company_api(settings).request(method, path, body=body), timeout=settings.tool_timeout_seconds
        )
    except Exception as exc:
        logger.info("Revert call failed: %s", type(exc).__name__)
        return None, "The company API could not be reached."
    if isinstance(response, dict) and "error" in response:
        return None, _short(response["error"])
    return response, ""


async def revert_change(settings: Any, company: Any, row: ChangeRecord, pane_ctx: Any = None) -> tuple[str, str]:
    """Undo one write. Returns reverted, conflict, cant_undo or failed, with a note."""
    if not row.reversible or not row.revert_path:
        return "cant_undo", ""
    if row.tool == "excel_write":
        from app.tools import excel_pane

        return await excel_pane.revert(pane_ctx, row)
    if row.tool in EXCEL_WRITE_TOOLS:
        from app.core import excel_changes

        return await excel_changes.revert(settings, row)
    if row.tool in WORD_WRITE_TOOLS:
        from app.core import word_changes

        return await word_changes.revert(settings, row)
    if row.tool != API_TOOL:
        connection = find_connection(company, row.tool)
        if connection is None:
            return "cant_undo", "This API connection was removed."
        settings = connection_settings(settings, connection)
    if row.revert_method == "DELETE":  # a create
        _response, problem = await _call(settings, "DELETE", row.revert_path)
        return ("failed", problem) if problem else ("reverted", "")
    match = match_write(company, row.tool, {"method": row.method, "path": row.path})
    sent = _sent(row, match.rule) if match else {}
    read = read_path(match.rule, match.values, sent) if match and match.rule.read else None
    if not read:
        return "failed", "The read path for this change is no longer configured."
    current, problem = await _call(settings, "GET", read)
    if problem or not current or not _has_root(match.rule, current):
        return "failed", problem or "The record could not be read."
    # A field this write emptied is expected to read back empty.
    emptied = {key: value for key, value in sent.items() if value not in (None, "")}
    unknown = _unreadable(row.before, match.rule, sent, row.method) or _unreadable(current, match.rule, emptied, "PATCH")
    if unknown:
        return "cant_undo", f"Not a number in the record: {', '.join(unknown)}"
    static = match.rule.static_body or {}
    before, after, now = (_view(item, match.rule, sent) for item in (row.before, row.after, current))
    if before.get("id") is None or after.get("id") != before.get("id"):
        after = {}  # the response was not the record, so what was sent is what to expect
    names = list(sent) or [key for key in after if key in before and key not in static]
    expected = {key: after[key] if key in after else sent[key] for key in names}
    changed = [key for key in names if key not in before or before[key] != expected[key]]
    if not changed:
        return ("reverted", "") if sent else ("conflict", "It is not clear what this change altered.")
    differs = [key for key in changed if key not in now or now[key] != expected[key]]
    if differs:
        return "conflict", f"Changed again since: {', '.join(differs)}"
    body = {key: before.get(key) for key in changed}
    if row.method == "PUT":  # a PUT replaces the record, so keep the other fields as they are now
        body = {**now, **body}
    if match.rule.body_root:  # such APIs clear a field with "", and the id is not one of the fields
        body = {match.rule.body_root: {key: "" if value is None else value for key, value in body.items() if key != "id"}}
    _response, problem = await _call(settings, row.method, row.path, {**body, **static})
    return ("failed", problem) if problem else ("reverted", "")


def _decision_line(row: ChangeRecord, outcome: str, note: str, company: Any) -> str:
    """One change, in words, for the event the model reads after a decision."""
    summary = summarize_change(row, company)
    if outcome == "accepted":
        return summary
    if outcome == "cant_undo":
        return f"{summary} (can't be undone, it stays applied)"
    if outcome == "conflict":
        return f"{summary} (not reverted, conflict. {note})"
    if outcome == "failed":
        return f"{summary} (revert failed, it stays applied. {note})"
    if row.tool in WORD_WRITE_TOOLS:
        from app.core import word_changes

        return word_changes.restored_line(row)
    if row.tool in (*EXCEL_WRITE_TOOLS, "excel_write") and isinstance(row.before, dict):
        from app.core import excel_changes

        return excel_changes.restored_line(row)
    if row.revert_method == "DELETE" and row.revert_path:
        return f"{_subject(row.revert_path)} removed (its creation was reverted)"
    rule = _rule(row, company)
    sent = _sent(row, rule)
    old = _view(row.before, rule, sent)
    restored = [
        f"{key} reverted" if any(word in str(key).lower() for word in _HIDDEN) else f"{key} reverted to {_short(old.get(key))}"
        for key, value in sent.items()
        if old.get(key) != value
    ]
    return f"{_subject(row.path)} {', '.join(restored) or 'reverted'}"


_STATUS = {"accepted": "accepted", "reverted": "reverted", "conflict": "revert_conflict"}


async def decide_changes(
    session, *, message: Message, company: Any, settings: Any, accept: bool, user_id: str, pane_ctx: Any = None
) -> dict:
    """Accept or reject every change in one changes message, newest first."""
    content = dict(message.content or {})
    items = {item["id"]: dict(item) for item in content.get("items") or []}
    query = select(ChangeRecord).where(ChangeRecord.id.in_(list(items)), ChangeRecord.company_id == company.customer_id)
    rows = {row.id: row for row in (await session.execute(query)).scalars()}
    unfinished = False
    lines: list[str] = []
    for change_id in reversed(list(items)):
        row = rows.get(change_id)
        if row is None or row.status != "applied":  # settled by an earlier try
            continue
        outcome, note = ("accepted", "") if accept else await revert_change(settings, company, row, pane_ctx)
        row.status = _STATUS.get(outcome, row.status)
        unfinished = unfinished or outcome == "failed"
        if outcome == "reverted":
            await _emit_change(session, row, "change.reverted")
        items[change_id].update(outcome=outcome, note=note)
        lines.append(_decision_line(row, outcome, note, company))
        content["items"] = [dict(item) for item in items.values()]  # copies, so the change is saved
        message.content = dict(content)
        await session.commit()  # each result is kept even if a later call breaks
    if not unfinished:  # a failed revert leaves the buttons, to try again
        content.update(decision="accepted" if accept else "rejected", decided_by=user_id)
        message.content = dict(content)
        await session.commit()
    from app.channels.slack_cards import queue_refresh

    await queue_refresh(session, message.id)
    from app.channels import teams_cards

    await teams_cards.queue_refresh(session, message.id)
    await session.commit()
    if lines:
        verb = "accepted" if accept else "rejected"
        await add_message(
            session,
            conversation_id=message.conversation_id,
            run_id=None,
            role="user",
            type="event",
            content={"text": f"User {verb} the changes: {'; '.join(lines)}", "staff_only": True},
        )
    return message.content


async def summary_company(session, company_id: str) -> Any:
    """What summarize_change needs to know about a company: the write mappings of every connection."""
    config = await session.get(CustomerConfig, company_id)
    return SimpleNamespace(
        company_api_write_paths=config.company_api_write_paths if config else None,
        company_api_connections=await load_connections(session, None, company_id),
    )


async def post_changes(session, *, run_id: str, conversation_id: str, only: list[str] | None = None) -> None:
    """One chat message listing what a run, and the agents it delegated to, changed."""
    children = select(AgentRun.id).where(AgentRun.parent_run_id == run_id)
    query = select(ChangeRecord).where(or_(ChangeRecord.run_id == run_id, ChangeRecord.run_id.in_(children)), ChangeRecord.status != "pending")
    if only is not None:
        query = select(ChangeRecord).where(ChangeRecord.id.in_(only))
    rows = list((await session.execute(query.order_by(ChangeRecord.created_at))).scalars())
    if not rows:
        return
    company = await summary_company(session, rows[0].company_id)
    items = [{"id": row.id, "summary": summarize_change(row, company), "reversible": row.reversible} for row in rows]
    await add_message(
        session,
        conversation_id=conversation_id,
        run_id=run_id or None,
        role="model",
        type="changes",
        content={
            "text": "\n".join(item["summary"] for item in items),
            "change_record_ids": [item["id"] for item in items],
            "items": items,
        },
    )
