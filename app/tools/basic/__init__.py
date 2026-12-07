"""Register search_knowledge, search_items, list_items, read_item and read_items for each source."""

from __future__ import annotations

import re

from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.knowledge.access import DATA_SOURCES
from app.tools.basic import drive, email, gmail, google_calendar, onedrive, outlook_calendar, outlook_mail, records, uploads, website
from app.tools.basic.common import (
    NO_MATCHES,
    SHORT_FILE,
    annotate_search,
    attach_catalog,
    expand_weak_search,
    find_in_text,
    finish_text,
    fit_find_result,
    merge_catalog_search,
    read_items,
    resolve_item_reference,
    search_knowledge,
)
from app.tools.basic.describe import describe_source
from app.knowledge.basic_schema import DESCRIPTIONS, describe_parameters, parameters, tool_name

_SEARCH = {
    "drive": drive.search_items,
    "email": email.search_items,
    "website": website.search_items,
    "uploads": uploads.search_items,
    "gmail": gmail.search_items,
    "google_calendar": google_calendar.search_items,
    "outlook_mail": outlook_mail.search_items,
    "outlook_calendar": outlook_calendar.search_items,
    "onedrive": onedrive.search_items,
    "company_records": records.search_items,
}
_LIST = {
    "drive": drive.list_items,
    "email": email.list_items,
    "website": website.list_items,
    "uploads": uploads.list_items,
    "gmail": gmail.list_items,
    "google_calendar": google_calendar.list_items,
    "outlook_mail": outlook_mail.list_items,
    "outlook_calendar": outlook_calendar.list_items,
    "onedrive": onedrive.list_items,
    "company_records": records.list_items,
}
_READ = {
    "drive": drive.read_item,
    "email": email.read_item,
    "website": website.read_item,
    "uploads": uploads.read_item,
    "gmail": gmail.read_item,
    "google_calendar": google_calendar.read_item,
    "outlook_mail": outlook_mail.read_item,
    "outlook_calendar": outlook_calendar.read_item,
    "onedrive": onedrive.read_item,
    "company_records": records.read_item,
}


def register(registry: Registry) -> None:
    for source in DATA_SOURCES:
        registry.register(ToolSpec(
            name=tool_name("search_knowledge", source),
            description=DESCRIPTIONS["search_knowledge"],
            parameters=parameters("search_knowledge", [source]),
            implementation=_knowledge(source),
        ))
        registry.register(ToolSpec(
            name=tool_name("search_items", source),
            description=_description("search_items", source),
            parameters=parameters("search_items", [source]),
            implementation=_search(source),
        ))
        registry.register(ToolSpec(
            name=tool_name("list_items", source),
            description=DESCRIPTIONS["list_items"],
            parameters=parameters("list_items", [source]),
            implementation=_list(source),
        ))
        registry.register(ToolSpec(
            name=tool_name("read_item", source),
            description=DESCRIPTIONS["read_item"],
            parameters=parameters("read_item", [source]),
            implementation=_read(source),
        ))
        registry.register(ToolSpec(
            name=tool_name("read_items", source),
            description=DESCRIPTIONS["read_items"],
            parameters=parameters("read_items", [source]),
            implementation=_reads(source),
        ))
        registry.register(ToolSpec(
            name=tool_name("find_in_item", source),
            description=DESCRIPTIONS["find_in_item"],
            parameters=parameters("find_in_item", [source]),
            implementation=_find(source),
        ))
    registry.register(ToolSpec(
        name="describe_source",
        description=(
            "Describe what a data source or one of its folders contains: subfolders, file counts, "
            "short descriptions, the most common entities, and recent items. Use this for a broad question "
            "before searching. File summaries are generated; read the file before relying on details."
        ),
        parameters=describe_parameters(list(DATA_SOURCES)),
        implementation=describe_source,
    ))


def _knowledge(bound: str):
    async def run(
        ctx: ToolContext,
        query: str,
        sources: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        item_type: str | None = None,
        top_k: int | None = None,
    ) -> dict:
        if sources and bound not in sources:
            return {"error": f"This tool searches {bound}."}
        return await search_knowledge(
            ctx,
            source=bound,
            query=query,
            sources=sources,
            date_from=date_from,
            date_to=date_to,
            item_type=item_type,
            top_k=top_k,
        )

    return run


def _description(operation: str, source: str) -> str:
    text = DESCRIPTIONS[operation]
    if source == "company_records":
        text += " These records are a copy made at the last sync. For current values or changes use the company API."
    if operation == "list_items" and source in {"gmail", "email", "outlook_mail"}:
        text += " Each message includes a snippet, a short preview, not the whole message."
    if operation == "list_items" and source in {"google_calendar", "outlook_calendar"}:
        text += (
            " With no dates, the list runs from today through the next 180 days. "
            "The result includes from and to. An empty list means nothing in that range, "
            "not that the calendar has no older events."
        )
    if operation == "search_items" and source in {"gmail", "email", "outlook_mail"}:
        text += (
            " Mail search matches every word. Put the sender in author, not in query. "
            "query may use subject: or has:attachment. If nothing is found, search again with fewer words, "
            "the sender only, or a synonym in the user's language before asking the user."
        )
    return text


def _search(bound: str):
    async def run(ctx: ToolContext, query: str = "", source: str | None = None, **kwargs) -> dict:
        refused = _refuse(bound, source)
        if refused:
            return refused

        async def once(text: str) -> dict:
            found = await _SEARCH[bound](ctx, query=text, **kwargs)
            return annotate_search(
                await merge_catalog_search(ctx, bound, text, found, parent=kwargs.get("parent"))
            )

        return await expand_weak_search(ctx, query or "", await once(query or ""), once)

    return run


def _list(bound: str):
    async def run(ctx: ToolContext, source: str | None = None, **kwargs) -> dict:
        refused = _refuse(bound, source)
        if refused:
            return refused
        found = await _LIST[bound](ctx, **kwargs)
        return await attach_catalog(ctx, bound, found)

    return run


def _page_result(
    ctx: ToolContext,
    result: dict,
    offset: int | None,
    max_chars: int | None,
    full: bool = False,
) -> dict:
    if not isinstance(result, dict) or not isinstance(result.get("text"), str) or result.get("error"):
        return result
    ceiling = ctx.settings.full_read_max_chars
    if full:
        limit = ceiling
        reserve = 0
    elif max_chars:
        limit = min(int(max_chars), ceiling)
        reserve = 0 if limit > ctx.settings.tool_result_max_chars else 800
    else:
        limit = ctx.settings.tool_result_max_chars
        reserve = 800
    paged = finish_text(result.get("text") or "", offset, limit, str(result.get("note") or ""), reserve=reserve)
    merged = dict(result)
    merged.pop("note", None)
    merged.update(paged)
    return merged


def _read(bound: str):
    async def run(
        ctx: ToolContext,
        item_id: str,
        source: str | None = None,
        max_chars: int | None = None,
        offset: int | None = None,
        full: bool | None = None,
    ) -> dict:
        refused = _refuse(bound, source)
        if refused:
            return refused
        item_id, error = await resolve_item_reference(ctx, item_id)
        if error:
            return error
        found = await _READ[bound](ctx, item_id=item_id, max_chars=max_chars)
        return _page_result(ctx, found, offset, max_chars, full=bool(full))

    return run


def _find(bound: str):
    async def run(
        ctx: ToolContext,
        item_id: str,
        query: str,
        context_lines: int | None = None,
        regex: bool | None = None,
        source: str | None = None,
    ) -> dict:
        refused = _refuse(bound, source)
        if refused:
            return refused
        if not str(query or "").strip():
            return {"error": "Say what to find."}
        item_id, error = await resolve_item_reference(ctx, item_id)
        if error:
            return error
        found = await _READ[bound](ctx, item_id=item_id, max_chars=None)
        if not isinstance(found, dict):
            return {"error": "Could not read that item."}
        if found.get("error"):
            return found
        window = 10 if context_lines is None else context_lines
        body = str(found.get("text") or "")
        name = str(found.get("name") or "")
        kind = str(found.get("item_type") or "")
        notebook = name.lower().endswith(".ipynb") or "ipynb" in kind or kind == "application/vnd.google.colaboratory"
        if regex:
            try:
                re.compile(str(query))
            except re.error:
                return {"error": "That is not a valid regular expression."}
        matches = find_in_text(body, query, window, regex=bool(regex), notebook=notebook)
        result = {
            "source": bound,
            "item_id": item_id,
            "name": found.get("name"),
            "query": query,
            "search": "full text",
            "total_characters": len(body),
            "matches": matches,
        }
        if not matches and len(body) < 20000:
            result["note"] = SHORT_FILE
        elif not matches:
            result["note"] = NO_MATCHES
        return fit_find_result(result)

    return run


def _reads(bound: str):
    async def run(ctx: ToolContext, item_ids: list[str], source: str | None = None) -> dict:
        refused = _refuse(bound, source)
        if refused:
            return refused

        async def one(ctx: ToolContext, item_id: str, max_chars: int | None = None) -> dict:
            item_id, error = await resolve_item_reference(ctx, item_id)
            if error:
                return error
            found = await _READ[bound](ctx, item_id=item_id, max_chars=max_chars)
            return _page_result(ctx, found, 0, max_chars)

        return await read_items(ctx, bound, item_ids, one)

    return run


def _refuse(bound: str, requested: str | None) -> dict | None:
    if requested and requested != bound:
        return {"error": f"This tool is for {bound}."}
    return None
