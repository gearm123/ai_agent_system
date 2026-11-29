"""Shared limits and the meaning-search used by every source."""

from __future__ import annotations

import re

from sqlalchemy import select

from app.core.permissions import scoped_customer_id
from app.core.types import ToolContext
from app.db.models import SourceItem
from app.knowledge.index import QUERY_TASK, search_chunks
from app.llm.gemini_client import GeminiNotConfigured

NOT_BUILT = "No embeddings for this source; use search_items, which searches names and summaries."


def clamp(value: int | None, default: int, upper: int) -> int:
    if value is None:
        return default
    return max(1, min(int(value), upper))


def page_offset(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        return max(0, int(cursor))
    except ValueError:
        return 0


def date_ok(stamp: str | None, date_from: str | None, date_to: str | None) -> bool:
    if not date_from and not date_to:
        return True
    day = (stamp or "")[:10]
    if not day:
        return False
    if date_from and day < date_from:
        return False
    if date_to and day > date_to:
        return False
    return True


def matches_text(row: dict, words: str) -> bool:
    if not words:
        return True
    haystack = " ".join(str(row.get(key) or "") for key in ("name", "text", "author", "item_id")).lower()
    return words.lower() in haystack


def public_item(row: dict) -> dict:
    item = {
        "item_id": row.get("item_id"),
        "name": row.get("name"),
        "date": row.get("date"),
        "item_type": row.get("item_type"),
        "author": row.get("author"),
        "parent": row.get("parent"),
    }
    snippet = " ".join(str(row.get("snippet") or "").split())
    if snippet:
        item["snippet"] = snippet[:300]
    return item


def find_in_text(
    text: str,
    query: str,
    context_lines: int = 10,
    limit: int = 15,
    regex: bool = False,
    notebook: bool = False,
) -> list[dict]:
    """Matching lines, best matches first. Line numbers start at 1.

    A notebook returns the whole cell. Other text returns the surrounding lines, up to ten on each side.
    Terms are whole words, case-insensitive. A regular expression matches the line as written.
    """
    lines = (text or "").splitlines()
    window = max(0, min(int(context_lines), 10))
    cells = _notebook_cells(lines) if notebook else []
    scored: list[tuple[int, int]] = []
    if regex:
        try:
            pattern = re.compile(str(query or ""), re.IGNORECASE)
        except re.error:
            return []
        for index, line in enumerate(lines):
            if pattern.search(line):
                scored.append((1, index))
    else:
        terms: list[str] = []
        for word in re.findall(r"\w+", str(query or ""), flags=re.UNICODE):
            term = word.lower()
            if term not in terms:
                terms.append(term)
        if not terms:
            return []
        for index, line in enumerate(lines):
            words = {word.lower() for word in re.findall(r"\w+", line, flags=re.UNICODE)}
            hits = sum(1 for term in terms if term in words)
            if hits:
                scored.append((hits, index))
    scored.sort(key=lambda item: (-item[0], item[1]))
    matches = []
    for hits, index in scored[: max(0, int(limit))]:
        start, end = _excerpt_span(lines, index, window, cells)
        matches.append({"line": index + 1, "terms": hits, "excerpt": "\n".join(lines[start:end])})
    return matches


def _notebook_cells(lines: list[str]) -> list[tuple[int, int]]:
    """Spans of cells written as 'Code:' or 'Note:' blocks."""
    starts = [
        index
        for index, line in enumerate(lines)
        if line in {"Code:", "Note:"} and (index == 0 or lines[index - 1] == "")
    ]
    spans = []
    for number, start in enumerate(starts):
        end = starts[number + 1] if number + 1 < len(starts) else len(lines)
        while end > start and lines[end - 1] == "":
            end -= 1
        spans.append((start, end))
    return spans


def _excerpt_span(
    lines: list[str],
    index: int,
    window: int,
    cells: list[tuple[int, int]],
) -> tuple[int, int]:
    for start, end in cells:
        if start <= index < end:
            return start, end
    return max(0, index - window), min(len(lines), index + window + 1)


def finish_text(text: str, offset: int | None, limit: int, note: str = "", reserve: int = 800) -> dict:
    """Return one window of a long text and where the next window starts."""
    start = max(0, int(offset or 0))
    body = text or ""
    window = max(500, int(limit) - max(0, int(reserve)))
    chunk = body[start : start + window]
    fields: dict = {"text": chunk}
    notes = [note.strip()] if note and note.strip() else []
    end = start + len(chunk)
    if end < len(body):
        fields["truncated"] = True
        fields["continue_from"] = end
        fields["total_characters"] = len(body)
        notes.append(f"PARTIAL: read characters {start}–{end} of at least {len(body)}; say so or continue")
    if notes:
        fields["note"] = " ".join(notes)
    return fields


def page(rows: list[dict], offset: int, limit: int) -> dict:
    window = rows[offset : offset + limit]
    result: dict = {"items": [public_item(row) for row in window]}
    if offset + limit < len(rows):
        result["next_cursor"] = str(offset + limit)
    return result


async def search_knowledge(
    ctx: ToolContext,
    source: str,
    query: str,
    sources: list[str] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    item_type: str | None = None,
    top_k: int | None = None,
) -> dict:
    if source not in ctx.data_sources:
        return {"error": "This agent cannot search that source.", "allowed_sources": list(ctx.data_sources)}
    if sources and source not in sources:
        return {"error": f"This tool searches {source}."}
    try:
        vector = await ctx.gemini.embed(query, task_type=QUERY_TASK)
    except GeminiNotConfigured:
        return {"error": "Embeddings are not configured. Set GEMINI_API_KEY."}
    except Exception as exc:
        return {"error": f"Could not embed the question: {exc}"}
    limit = clamp(top_k, 5, 15)
    found = await search_chunks(
        ctx.session,
        customer_id=ctx.customer_id,
        sources=[source],
        query_embedding=vector,
        limit=limit * 4,
    )
    passages = []
    for row in found:
        if not _passage_allowed(ctx, row):
            continue
        if item_type and (row.get("item_type") or "") != item_type:
            continue
        if not date_ok(row.get("item_date"), date_from, date_to):
            continue
        passages.append(
            {
                "source": row["source"],
                "item_id": row["item_id"],
                "name": row["name"],
                "passage": row["passage"],
                "score": row["score"],
            }
        )
        if len(passages) >= limit:
            break
    summaries = await _summaries(ctx.session, ctx.customer_id, source, [item["item_id"] for item in passages])
    for passage in passages:
        passage["summary"] = summaries.get(str(passage["item_id"]), "")
    result: dict = {"passages": passages}
    if not passages:
        result["note"] = NOT_BUILT
    return result


async def attach_catalog(ctx: ToolContext, source: str, result: dict) -> dict:
    """Add the catalog summary, doc type, and dates onto listed items."""
    if not isinstance(result, dict):
        return result
    items = result.get("items")
    if not isinstance(items, list) or not items:
        return result
    rows = await _rows_by_id(ctx.session, ctx.customer_id, source, [item.get("item_id") for item in items])
    for item in items:
        _paint(item, rows.get(str(item.get("item_id") or "")))
    return result


async def merge_catalog_search(
    ctx: ToolContext,
    source: str,
    query: str,
    result: dict,
    parent: str | None = None,
) -> dict:
    """Keep the source's own hits, and add catalog hits on name, path, summary, and entities."""
    result = await attach_catalog(ctx, source, result)
    if not isinstance(result, dict) or result.get("error") or not (query or "").strip():
        if isinstance(result, dict) and parent:
            result["items"] = [
                item
                for item in list(result.get("items") or [])
                if _folder_matches(str(item.get("parent") or ""), parent, missing_ok=True)
            ]
        return result
    items = [
        item
        for item in list(result.get("items") or [])
        if _folder_matches(str(item.get("parent") or ""), parent, missing_ok=True)
    ]
    seen = {str(item.get("item_id") or "") for item in items}
    needle = query.strip().lower()
    for row in await _catalog_rows(ctx.session, ctx.customer_id, source):
        if row.item_id in seen or not _catalog_visible(ctx, source, row):
            continue
        if not _folder_matches(row.path or "", parent, missing_ok=False):
            continue
        blob = " ".join(
            [
                row.name or "",
                row.path or "",
                row.summary or "",
                " ".join(str(value) for values in (row.entities or {}).values() if isinstance(values, list) for value in values),
            ]
        ).lower()
        if needle not in blob:
            continue
        painted = _paint({}, row)
        painted["_from_catalog"] = True
        items.append(painted)
        seen.add(row.item_id)
        if len(items) >= 50:
            break
    result["items"] = _rank_matches(query, items)
    return result


def _rank_matches(query: str, items: list[dict]) -> list[dict]:
    """Name and summary matches come before matches that exist only in the full text."""
    needle = " ".join(str(query or "").lower().split())
    words = [word for word in needle.split() if len(word) >= 3]

    def hits(blob: str) -> bool:
        if needle and needle in blob:
            return True
        return bool(words) and all(word in blob for word in words)

    ranked = []
    for item in items:
        name = f"{item.get('name') or ''} {item.get('parent') or ''}".lower()
        summary = str(item.get("summary") or "").lower()
        from_catalog = bool(item.pop("_from_catalog", False))
        if hits(name):
            reason = "name"
        elif hits(summary):
            reason = "summary"
        elif from_catalog:
            reason = "catalog"
        else:
            reason = "full text"
        item["matched_because"] = {
            "name": "Matched in the name.",
            "summary": "Matched in the summary.",
            "catalog": "Matched in the catalog.",
            "full text": "Matched only in the full text.",
        }[reason]
        ranked.append(({"name": 0, "summary": 1, "catalog": 2, "full text": 3}[reason], item))
    ranked.sort(key=lambda pair: pair[0])
    return [item for _rank, item in ranked]


WEAK_MATCHES = "Weak matches only. Retry with synonyms and Hebrew terms before concluding."
FOLDER_ONLY = "This covers one folder; use search_items to search all of the source."
SHORT_FILE = "No matches. The file is short; read it to confirm."
NO_MATCHES = "0 matches for these terms; try other terms or read the file,"


def append_note(result: dict, sentence: str) -> None:
    note = str(result.get("note") or "").strip()
    if sentence in note:
        return
    result["note"] = f"{note} {sentence}".strip() if note else sentence


def annotate_search(result: dict) -> dict:
    """An empty search, or one whose hits are only in the full text, asks for another try."""
    if not isinstance(result, dict) or result.get("error"):
        return result
    items = result.get("items")
    if not isinstance(items, list):
        return result
    only_full_text = all(
        isinstance(item, dict) and item.get("matched_because") == "Matched only in the full text."
        for item in items
    )
    if not items or only_full_text:
        append_note(result, WEAK_MATCHES)
    return result


def _paint(item: dict, row: SourceItem | None) -> dict:
    item["summary"] = row.summary if row else ""
    item["doc_type"] = row.doc_type if row else ""
    item["key_dates"] = row.key_dates or {} if row else {}
    if row and (row.path or ""):
        item["parent"] = row.path
    if row and not item.get("item_id"):
        item["item_id"] = row.item_id
        item["name"] = row.name
        item["date"] = row.item_date
    return item


def _folder_matches(path: str, parent: str | None, *, missing_ok: bool) -> bool:
    folder = (parent or "").strip().strip("/")
    if not folder:
        return True
    stored = (path or "").strip()
    if not stored:
        return missing_ok
    lowered = stored.lower()
    wanted = folder.lower()
    return lowered == wanted or lowered.startswith(wanted + "/")


def _catalog_visible(ctx: ToolContext, source: str, row: SourceItem) -> bool:
    if source == "drive" and ctx.settings.drive_folders:
        folder = (row.path or "").split("/")[0]
        return bool(folder) and folder in set(ctx.permissions.drive_folders)
    if source == "uploads" and ctx.permissions.enforce_customer_scope:
        buyer, error = scoped_customer_id(ctx, None)
        if error or not buyer:
            return False
        return (row.owner_id or "") == buyer
    return True


async def _catalog_rows(session, customer_id: str, source: str) -> list[SourceItem]:
    result = await session.execute(
        select(SourceItem).where(SourceItem.customer_id == customer_id, SourceItem.source == source)
    )
    return list(result.scalars().all())


async def _rows_by_id(session, customer_id: str, source: str, item_ids: list) -> dict[str, SourceItem]:
    ids = [str(item_id) for item_id in item_ids if item_id]
    if not ids:
        return {}
    result = await session.execute(
        select(SourceItem).where(
            SourceItem.customer_id == customer_id,
            SourceItem.source == source,
            SourceItem.item_id.in_(ids),
        )
    )
    return {row.item_id: row for row in result.scalars().all()}


async def _summaries(session, customer_id: str, source: str, item_ids: list) -> dict[str, str]:
    rows = await _rows_by_id(session, customer_id, source, item_ids)
    return {item_id: row.summary or "" for item_id, row in rows.items()}


def _passage_allowed(ctx: ToolContext, row: dict) -> bool:
    if row["source"] == "drive" and ctx.settings.drive_folders:
        folders = ctx.permissions.drive_folders
        return bool(folders) and row.get("folder") in folders
    if row["source"] == "uploads" and ctx.permissions.enforce_customer_scope:
        buyer, error = scoped_customer_id(ctx, None)
        if error or not buyer:
            return False
        return row.get("owner_id") == buyer
    return True


async def read_items(ctx: ToolContext, source: str, item_ids: list[str], read_one) -> dict:
    """Read up to five items. Each item is truncated on its own and keeps a valid result."""
    if not isinstance(item_ids, list) or not item_ids:
        return {"error": "item_ids is required."}
    if len(item_ids) > 5:
        return {"error": "At most 5 items can be read at once."}
    limit = ctx.settings.tool_result_max_chars
    items = []
    for item_id in item_ids:
        loaded = await read_one(ctx, item_id=str(item_id), max_chars=limit)
        if not isinstance(loaded, dict):
            loaded = {"item_id": str(item_id), "error": "Could not read that item."}
        items.append(loaded)
    return {"items": items}
