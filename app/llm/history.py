"""Provider-neutral history converted to and from Gemini contents."""

from __future__ import annotations

import base64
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
    visible = [message for message in messages if getattr(message, "type", None) not in {"note", "aside", "changes"}]
    visible = _after_open_calls(visible)
    window = list(visible) if len(visible) <= limit else list(visible[-limit:])
    while window and not _is_user_turn(window[0]):
        window.pop(0)
    return window


def _after_open_calls(messages: list[Any]) -> list[Any]:
    """A decision made while a reply was being written moves after that reply's pending tool results."""
    ordered: list[Any] = []
    held: list[Any] = []
    waiting = 0
    for message in messages:
        kind = getattr(message, "type", None)
        if waiting and kind == "event" and (getattr(message, "content", None) or {}).get("staff_only"):
            held.append(message)
            continue
        ordered.append(message)
        if kind == "function_call":
            waiting += 1
        elif kind == "function_response":
            waiting = max(0, waiting - 1)
        if not waiting:
            ordered.extend(held)
            held = []
    return ordered + held


def _is_user_turn(message: Any) -> bool:
    role = getattr(message, "role", None)
    kind = getattr(message, "type", None)
    if role == "user" and kind in {"text", "event"}:
        return True
    return role == "staff" and kind == "text"


def history_composition(messages: list[Any]) -> dict[str, Any]:
    """What of this window is actually sent: message count, size, tool-result compaction, and the compact notes."""
    current = _latest_run(messages)
    compacted = 0
    full = 0
    sent: list[Any] = []
    for message in messages:
        if getattr(message, "type", None) in {"notice", "aside", "note", "changes"}:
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
    notes: list[str] = []
    for message in sent:
        content = getattr(message, "content", None) or {}
        chars += len(json.dumps(content, ensure_ascii=False, default=str))
        if getattr(message, "type", None) != "function_response":
            continue
        run_id = getattr(message, "run_id", None)
        if not (current and run_id and run_id != current):
            continue
        result = content.get("result")
        if not isinstance(result, dict):
            result = {"result": result}
        note = str(compact_tool_result(str(content.get("name") or ""), result).get("note") or "")
        if note:
            notes.append(note)
    return {
        "history_messages": len(sent),
        "history_chars": chars,
        "compacted_results": compacted,
        "full_results": full,
        "compacted_text": "\n".join(notes),
    }


def to_gemini_contents(
    messages: list[Any], images: dict[str, dict[int, tuple[str, bytes]]] | None = None
) -> list[types.Content]:
    """``images`` holds attachment bytes by message id and position. Other messages keep their stored text note."""
    token = _current_run.set(_latest_run(messages))
    try:
        return _to_gemini_contents(messages, images or {})
    finally:
        _current_run.reset(token)


def _latest_run(messages: list[Any]) -> str | None:
    current = None
    for message in messages:
        run_id = getattr(message, "run_id", None)
        if run_id:
            current = run_id
    return current


def _to_gemini_contents(messages: list[Any], images: dict) -> list[types.Content]:
    contents: list[types.Content] = []
    role: str | None = None
    parts: list[types.Part] = []
    responding = False

    def flush() -> None:
        nonlocal role, parts
        if parts and role is not None:
            contents.append(types.Content(role=role, parts=list(parts)))
        role = None
        parts = []

    for message in messages:
        if getattr(message, "type", None) in {"notice", "aside", "changes"}:
            continue
        content = getattr(message, "content", None) or {}
        if (
            getattr(message, "role", None) == "model"
            and getattr(message, "type", None) == "text"
            and str(content.get("text") or "").startswith("I could not complete this request.")
        ):
            continue
        message_role, new_parts = _parts(message, images.get(getattr(message, "id", None)) or {})
        # Function responses share the user role but keep a turn of their own.
        is_response = getattr(message, "type", None) == "function_response"
        if role is None:
            role = message_role
        elif message_role != role or is_response != responding:
            flush()
            role = message_role
        responding = is_response
        parts.extend(new_parts)
    flush()
    return contents


def _parts(message: Any, images: dict[int, tuple[str, bytes]]) -> tuple[str, list[types.Part]]:
    role, part = _one_part(message)
    parts = [part]
    if role == "user" and message.type == "text":
        for index, document in enumerate((message.content or {}).get("documents") or []):
            name = document.get("name") or "document"
            body = document.get("text") or ""
            if index in images:
                mime, data = images[index]
                parts.append(types.Part.from_text(text=f"Attached image: {name}"))
                parts.append(types.Part.from_bytes(data=data, mime_type=mime))
                continue
            parts.append(types.Part.from_text(text=f"Attached document: {name}\n{body}"))
    return role, parts


def _item_line(item: dict) -> str:
    """Name, source, folder, date and item_id, so a later turn can still refer to the item."""
    name = str(item.get("name") or "").strip()
    source = str(item.get("source") or "").strip()
    folder = str(item.get("parent") or item.get("folder") or "").strip()
    date = str(item.get("date") or "")[:10]
    item_id = str(item.get("item_id") or "").strip()
    if not any((name, source, folder, date, item_id)):
        return ""
    return f"{name} | {source} | {folder} | {date} | {item_id}"


def _listed_items(result: dict) -> list | None:
    items = result.get("items")
    if isinstance(items, list):
        return items
    groups = result.get("searches")
    if not isinstance(groups, list):
        return None
    collected: list = []
    for group in groups:
        if isinstance(group, dict) and isinstance(group.get("items"), list):
            collected.extend(item for item in group["items"] if isinstance(item, dict))
    return collected


def compact_tool_result(name: str, result: dict) -> dict:
    """A short stand-in for a tool result from an earlier run. Each item keeps its identity."""
    items = _listed_items(result)
    if isinstance(items, list):
        lines = [_item_line(item) for item in items if isinstance(item, dict)]
        lines = [line for line in lines if line]
        detail = f"{len(items)} items"
        groups = result.get("searches")
        if isinstance(groups, list):
            labels = [
                str(group.get("terms") or "").strip()
                for group in groups
                if isinstance(group, dict) and str(group.get("terms") or "").strip()
            ]
            if labels:
                detail += "\n" + "\n".join(f"terms: {label}" for label in labels)
        if lines:
            detail += "\n" + "\n".join(lines)
        return {"note": f"[{name}: {detail}]"}
    line = _item_line(result)
    if line:
        return {"note": f"[{line}]"}
    label = str(result.get("name") or name or "result").strip()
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
        return "model", _signed(types.Part.from_text(text=str(content.get("text") or "")), content)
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
        return "model", _signed(part, content)
    if role == "tool" and kind == "function_response":
        response = content.get("result")
        if not isinstance(response, dict):
            response = {"result": response}
        response = _without_empty(_compact_if_old(message, response))
        call_id = content.get("id")
        name = str(content.get("name") or "")
        part = types.Part.from_function_response(name=name, response=response)
        if call_id and part.function_response is not None:
            part.function_response.id = call_id
        return "user", part
    raise ValueError(f"Cannot convert message role={role} type={kind}")


def _without_empty(value: Any) -> Any:
    """Drop fields that hold an empty string, null or an empty list, at every depth."""
    if isinstance(value, dict):
        cleaned = {key: _without_empty(item) for key, item in value.items()}
        return {key: item for key, item in cleaned.items() if item is not None and item != "" and item != []}
    if isinstance(value, list):
        return [_without_empty(item) for item in value]
    return value


def from_gemini_response(response: Any) -> list[NeutralMessage]:
    candidates = getattr(response, "candidates", None) or []
    parts: list[Any] = []
    if candidates:
        content = getattr(candidates[0], "content", None)
        parts = list(getattr(content, "parts", None) or [])
    messages: list[NeutralMessage] = []
    calls: list[NeutralMessage] = []
    texts: list[dict] = []
    for part in parts:
        function_call = getattr(part, "function_call", None)
        if function_call is not None and getattr(function_call, "name", None):
            args = plain_args(getattr(function_call, "args", None))
            call_id = getattr(function_call, "id", None) or str(uuid.uuid4())
            calls.append(
                NeutralMessage(
                    role="model",
                    type="function_call",
                    content={"id": call_id, "name": function_call.name, "args": args, **_signature(part)},
                )
            )
            continue
        text = getattr(part, "text", None)
        if text:
            texts.append({"text": text, **_signature(part)})
    if calls:
        messages.extend(calls)
        # Text returned with a tool call is the model's process, not the answer.
        for content in texts:
            messages.append(NeutralMessage(role="model", type="aside", content=content))
        return messages
    for content in texts:
        messages.append(NeutralMessage(role="model", type="text", content=content))
    if not messages:
        text = getattr(response, "text", None)
        if text:
            messages.append(NeutralMessage(role="model", type="text", content={"text": text}))
    return messages


def _signature(part: Any) -> dict:
    """The part's thought signature as base64, to be stored with the message."""
    value = getattr(part, "thought_signature", None)
    if not value:
        return {}
    return {"thought_signature": base64.b64encode(value).decode("ascii")}


def _signed(part: types.Part, content: dict) -> types.Part:
    value = content.get("thought_signature")
    if value:
        part.thought_signature = base64.b64decode(value)
    return part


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
