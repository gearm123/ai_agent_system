"""Shrink a large tool result to what the model needs. Only the model's copy is changed, never the raw result."""

from __future__ import annotations

import json
import re
from typing import Any

from app.connectors.api_connections import is_api_tool

_COMPANY_TOOLS = {
    "get_order", "search_orders", "get_customer", "search_customers", "search_purchase_orders",
    "get_purchase_order", "get_open_invoices", "get_business_summary",
}
_SOURCES = ("drive", "gmail", "google_calendar", "onedrive", "outlook_mail", "outlook_calendar")
# File reads (read_item, find_in_item) are left alone: they are already paged with continue_from.
_SOURCE_TOOLS = {f"{operation}_{source}" for operation in ("search_items", "list_items") for source in _SOURCES} | {
    "excel_list_worksheets", "excel_list_tables", "excel_read_range", "excel_read_table",
}
_PAGING = re.compile(
    r"^(page|per_?page|page_?(size|token|number|info)|limit|offset|start|start_?(index|at|cursor)|"
    r"next|next_?\w+|\w*cursor|has_?(next|more)\w*)$",
    re.IGNORECASE,
)
_QUERY_PAGING = re.compile(r"\b(first|after|limit|offset|page|cursor)\s*:")
_NOTE_KEY = "shaping_note"


def shaping_kind(name: str, args: dict[str, Any], external: bool) -> str | None:
    """Which paging advice fits this tool, or None when its results are not shaped."""
    if name == "word_read":
        return "document"
    if name == "excel_read":
        return "sheet"
    if is_api_tool(name):
        return "sql" if "sql" in args else "api"
    if name in _COMPANY_TOOLS:
        return "api"
    if external:
        return "mcp"
    if name in _SOURCE_TOOLS:
        return "source"
    return None


def shape_result(
    result: dict[str, Any], *, kind: str, args: dict[str, Any], max_chars: int, max_items: int, max_string: int
) -> tuple[dict[str, Any], bool]:
    """A shaped copy of the result, and whether anything was cut (dropping empty values is not a cut)."""
    source = dict(result)
    plain_text = False
    if kind == "mcp" and isinstance(source.get("output"), str):
        parsed = _parsed(source["output"])
        if parsed is None:
            plain_text = True  # one block of text: only the total limit applies to it
        else:
            source["output"] = parsed

    counts: dict[str, int] = {}
    cut = False

    def clean(value: Any, key: str, row: bool) -> Any:
        """``row`` marks a list inside a list, whose positions must stay as they are."""
        nonlocal cut
        if isinstance(value, dict):
            cleaned = {name: clean(item, name, False) for name, item in value.items()}
            return {name: item for name, item in cleaned.items() if not _empty(item)}
        if isinstance(value, list):
            if not row and key != "columns" and len(value) > max_items:
                counts[key or "items"] = len(value)
                value = value[:max_items]
                cut = True
            items = [clean(item, key, isinstance(item, list)) for item in value]
            return items if row else [item for item in items if not _empty(item)]
        if isinstance(value, str) and len(value) > max_string and not (plain_text and key == "output"):
            cut = True
            return f"{value[:max_string]}… [cut {len(value) - max_string} characters]"
        return value

    shaped = clean(source, "", False)
    if not cut and _size(shaped) <= max_chars:
        # JSON text with nothing to drop is passed on exactly as the server wrote it.
        return (dict(result) if shaped == source else shaped), False

    hint = _hint(kind, args, result)
    over = _size(shaped) > max_chars
    if over:
        shaped = _fit(shaped, max(200, max_chars - len(hint) - 400), counts)
    parts = [f"{name}: {total} in total, more exist than shown." for name, total in counts.items()]
    if over:
        parts.append(f"The result was cut to fit {max_chars} characters.")
    elif not counts:
        parts.append("Long text was cut.")
    shaped["truncated"] = True
    shaped[_NOTE_KEY] = " ".join([*parts[:6], hint])
    return shaped, True


def _fit(value: dict[str, Any], budget: int, counts: dict[str, int]) -> dict[str, Any]:
    """Shorten the largest list, then the longest text, until the JSON fits."""
    for _ in range(200):
        size = _size(value)
        if size <= budget:
            return value
        lists: list[tuple[int, Any, Any, str]] = []
        texts: list[tuple[int, Any, Any, str]] = []
        _collect(value, "", False, lists, texts)
        if lists:
            length, holder, slot, key = max(lists, key=lambda entry: entry[0])
            items = holder[slot]
            counts.setdefault(key or "items", len(items))
            # Drop about as many items as the excess needs, and at least one.
            drop = max(1, min(len(items) - 1, int(len(items) * (size - budget) / max(length, 1)) + 1))
            holder[slot] = items[: len(items) - drop]
            continue
        if texts:
            length, holder, slot, _key = max(texts, key=lambda entry: entry[0])
            keep = max(100, length - (size - budget) - 60)
            if keep < length - 40:
                holder[slot] = f"{holder[slot][:keep]}… [cut {length - keep} characters]"
                continue
        break
    # Nothing left to shorten, such as thousands of keys: keep the start of it as text.
    encoded = _encoded(value)
    keep = budget
    while keep > 0 and _size({"preview": encoded[:keep]}) > budget:
        keep = int(keep * 0.8)
    return {"preview": encoded[:keep]}


def _collect(value: Any, key: str, row: bool, lists: list, texts: list) -> None:
    children = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for slot, item in children:
        name = slot if isinstance(slot, str) else key
        nested_row = isinstance(value, list) and isinstance(item, list)
        if isinstance(item, list) and len(item) > 1 and not nested_row and name != "columns":
            lists.append((_size(item), value, slot, name))
        elif isinstance(item, str) and len(item) > 200:
            texts.append((len(item), value, slot, name))
        _collect(item, name, nested_row, lists, texts)


def _hint(kind: str, args: dict[str, Any], result: dict[str, Any]) -> str:
    if kind == "sql":
        return "To get the rest, run a smaller query, or use LIMIT and OFFSET."
    if kind == "source":
        return "To get the rest, use a narrower search, or read the next rows or a smaller range."
    if kind == "document":
        return "To get the rest, call word_read again with start set to the next paragraph number."
    if kind == "sheet":
        return "To get the rest, call excel_read again with start set to next_start, or read a smaller range."
    if kind == "mcp":
        return "To get the rest, call the tool again with a narrower filter or its next page."
    found: list[str] = []

    def scan(value: Any, depth: int) -> None:
        if isinstance(value, dict) and depth < 4:
            for name, item in value.items():
                if _PAGING.match(str(name)) and name not in found:
                    found.append(str(name))
                scan(item, depth + 1)

    for part in (args.get("params"), args.get("variables"), result):
        scan(part, 0)
    found += [name for name in _QUERY_PAGING.findall(str(args.get("query") or "")) if name not in found]
    paging = f" Paging fields seen: {', '.join(found[:8])}." if found else ""
    return f"To get the rest, call again with the next page or a narrower filter.{paging}"


def _empty(value: Any) -> bool:
    return value is None or (isinstance(value, (str, list, dict)) and not value)


def _parsed(text: str) -> Any:
    if not text.lstrip().startswith(("{", "[")):
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _encoded(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _size(value: Any) -> int:
    return len(_encoded(value))
