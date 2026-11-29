"""Provider-neutral history converted to and from Gemini contents."""

from __future__ import annotations

import json
import uuid
from contextvars import ContextVar
from typing import Any

from google.genai import types

from app.core.types import NeutralMessage
from app.llm.keyboard import layout_note

_current_run: ContextVar[str | None] = ContextVar("gemini_current_run", default=None)


def trim_history(messages: list[Any], limit: int) -> list[Any]:
    """Keep the newest messages, and start the window on a user turn.

    A user turn is text the person wrote or a system event. A function call is
    never kept without the turn that produced it, and a function response is
    never kept without its call.
    """
    if limit <= 0:
        return []
    visible = [message for message in messages if getattr(message, "type", None) not in {"note", "aside"}]
    window = list(visible) if len(visible) <= limit else list(visible[-limit:])
    while window and not _is_user_turn(window[0]):
        window.pop(0)
    return window


def _is_user_turn(message: Any) -> bool:
    role = getattr(message, "role", None)
    kind = getattr(message, "type", None)
    if role == "user" and kind in {"text", "event"}:
        return True
    return role == "staff" and kind == "text"


def history_composition(messages: list[Any]) -> dict[str, int]:
    """What of this window is actually sent: message count, size, and tool-result compaction."""
    current = _latest_run(messages)
    compacted = 0
    full = 0
    sent: list[Any] = []
    for message in messages:
        if getattr(message, "type", None) in {"notice", "aside", "note"}:
            continue
        content = getattr(message, "content", None) or {}
        if (
            getattr(message, "role", None) == "model"
            and getattr(message, "type", None) == "text"
            and str(content.get("text") or "").startswith("I could not complete this request.")
        ):
            continue
        sent.append(message)
        if getattr(message, "type", None) == "function_response":
            run_id = getattr(message, "run_id", None)
            if current and run_id and run_id != current:
                compacted += 1
            else:
                full += 1
    chars = 0
    for message in sent:
        chars += len(json.dumps(getattr(message, "content", None) or {}, ensure_ascii=False, default=str))
    return {
        "history_messages": len(sent),
        "history_chars": chars,
        "compacted_results": compacted,
        "full_results": full,
    }


def to_gemini_contents(messages: list[Any]) -> list[types.Content]:
    token = _current_run.set(_latest_run(messages))
    try:
        return _to_gemini_contents(messages)
    finally:
        _current_run.reset(token)


def _latest_run(messages: list[Any]) -> str | None:
    current = None
    for message in messages:
        run_id = getattr(message, "run_id", None)
        if run_id:
            current = run_id
    return current


def _to_gemini_contents(messages: list[Any]) -> list[types.Content]:
    contents: list[types.Content] = []
    role: str | None = None
    parts: list[types.Part] = []

    def flush() -> None:
        nonlocal role, parts
        if parts and role is not None:
            contents.append(types.Content(role=role, parts=list(parts)))
        role = None
        parts = []

    for message in messages:
        if getattr(message, "type", None) in {"notice", "aside"}:
            continue
        content = getattr(message, "content", None) or {}
        if (
            getattr(message, "role", None) == "model"
            and getattr(message, "type", None) == "text"
            and str(content.get("text") or "").startswith("I could not complete this request.")
        ):
            continue
        message_role, new_parts = _parts(message)
        if role is None:
            role = message_role
        elif message_role != role:
            flush()
            role = message_role
        parts.extend(new_parts)
    flush()
    return contents


def _parts(message: Any) -> tuple[str, list[types.Part]]:
    role, part = _one_part(message)
    parts = [part]
    if role == "user" and message.type == "text":
        for document in (message.content or {}).get("documents") or []:
            name = document.get("name") or "document"
            body = document.get("text") or ""
            parts.append(types.Part.from_text(text=f"Attached document: {name}\n{body}"))
    return role, parts


def compact_tool_result(name: str, result: dict) -> dict:
    """A one-line stand-in for a tool result from an earlier run."""
    items = result.get("items")
    if isinstance(items, list):
        titles = [str(item.get("name") or "").strip() for item in items[:3]]
        titles = [title for title in titles if title]
        detail = f"{len(items)} items"
        if titles:
            detail += ": " + ", ".join(titles)
        return {"note": f"[{name}: {detail}]"}
    label = str(result.get("name") or name or "result").strip()
    kind = str(result.get("item_type") or "").strip()
    summary = " ".join(str(result.get("summary") or "").split())
    if summary.lower() == label.lower():
        summary = ""
    extra = ", ".join(part for part in (kind, summary[:80]) if part)
    if extra:
        return {"note": f"[{label}: {extra}]"}
    return {"note": f"[{label}]"}


def _compact_if_old(message: Any, result: dict) -> dict:
    current = _current_run.get()
    run_id = getattr(message, "run_id", None)
    if not current or not run_id or run_id == current:
        return result
    return compact_tool_result(str((message.content or {}).get("name") or ""), result)


def _one_part(message: Any) -> tuple[str, types.Part]:
    role = message.role
    kind = message.type
    content = message.content or {}
    if role == "user" and kind == "text":
        return "user", types.Part.from_text(text=layout_note(str(content.get("text") or "")))
    if role == "user" and kind == "event":
        body = str(content.get("text") or "")
        return "user", types.Part.from_text(text=f"[System event] {body}")
    if role == "staff" and kind == "text":
        name = str(content.get("author_name") or content.get("author_id") or "Team")
        body = str(content.get("text") or "")
        return "model", types.Part.from_text(text=f"[Team member {name}]: {body}")
    if role == "model" and kind == "text":
        return "model", types.Part.from_text(text=str(content.get("text") or ""))
    if role == "model" and kind == "function_call":
        part = types.Part.from_function_call(
            name=str(content.get("name") or ""),
            args=content.get("args") or {},
        )
        call_id = content.get("id")
        if call_id and getattr(part, "function_call", None) is not None:
            try:
                part.function_call.id = call_id
            except (AttributeError, TypeError):
                pass
        return "model", part
    if role == "tool" and kind == "function_response":
        response = content.get("result")
        if not isinstance(response, dict):
            response = {"result": response}
        response = _compact_if_old(message, response)
        call_id = content.get("id")
        name = str(content.get("name") or "")
        part = types.Part.from_function_response(name=name, response=response)
        if call_id and part.function_response is not None:
            part.function_response.id = call_id
        return "tool", part
    raise ValueError(f"Cannot convert message role={role} type={kind}")


def from_gemini_response(response: Any) -> list[NeutralMessage]:
    candidates = getattr(response, "candidates", None) or []
    parts: list[Any] = []
    if candidates:
        content = getattr(candidates[0], "content", None)
        parts = list(getattr(content, "parts", None) or [])
    messages: list[NeutralMessage] = []
    calls: list[NeutralMessage] = []
    texts: list[str] = []
    for part in parts:
        function_call = getattr(part, "function_call", None)
        if function_call is not None and getattr(function_call, "name", None):
            args = plain_args(getattr(function_call, "args", None))
            call_id = getattr(function_call, "id", None) or str(uuid.uuid4())
            calls.append(
                NeutralMessage(
                    role="model",
                    type="function_call",
                    content={"id": call_id, "name": function_call.name, "args": args},
                )
            )
            continue
        text = getattr(part, "text", None)
        if text:
            texts.append(text)
    if calls:
        messages.extend(calls)
        # Text returned with a tool call is the model's process, not the answer.
        for text in texts:
            messages.append(NeutralMessage(role="model", type="aside", content={"text": text}))
        return messages
    for text in texts:
        messages.append(NeutralMessage(role="model", type="text", content={"text": text}))
    if not messages:
        text = getattr(response, "text", None)
        if text:
            messages.append(NeutralMessage(role="model", type="text", content={"text": text}))
    return messages


def plain_args(value: Any) -> dict:
    """JSON-safe arguments. Gemini may hand back a mapping that is not a dict."""
    if value is None:
        return {}
    if hasattr(value, "model_dump"):
        dumped = value.model_dump()
        if isinstance(dumped, dict):
            return {str(key): _plain(item) for key, item in dumped.items()}
    if isinstance(value, dict) or hasattr(value, "items"):
        return {str(key): _plain(item) for key, item in value.items()}
    return {}


def _plain(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict) or hasattr(value, "items"):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return str(value)


def token_usage(response: Any) -> dict[str, int | None]:
    """Input, output, thinking, and cached counts for one Gemini call."""
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return {}

    def number(name: str) -> int | None:
        value = getattr(usage, name, None)
        return int(value) if value is not None else None

    return {
        "input": number("prompt_token_count"),
        "output": number("candidates_token_count"),
        "thinking": number("thoughts_token_count"),
        "cached": number("cached_content_token_count"),
    }
