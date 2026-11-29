"""Shared limits and the meaning-search used by every source."""

from __future__ import annotations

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


def find_in_text(text: str, query: str, context_lines: int = 3, limit: int = 15) -> list[dict]:
    """Matching lines with surrounding context. Line numbers start at 1."""
    needle = " ".join(str(query or "").split()).lower()
    if not needle:
        return []
    lines = (text or "").splitlines()
    window = max(0, min(int(context_lines), 10))
    matches = []
    for index, line in enumerate(lines):
        if needle not in line.lower():
            continue
        start = max(0, index - window)
        end = min(len(lines), index + window + 1)
        matches.append({"line": index + 1, "excerpt": "\n".join(lines[start:end])})
        if len(matches) >= limit:
            break
    return matches


def finish_text(text: str, offset: int | None, limit: int, note: str = "") -> dict:
    """Return one window of a long text and where the next window starts."""
    start = max(0, int(offset or 0))
    body = text or ""
    window = max(500, int(limit) - 800)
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


async def merge_catalog_search(ctx: ToolContext, source: str, query: str, result: dict) -> dict:
    """Keep the source's own hits, and add catalog hits on name, path, summary, and entities."""
    result = await attach_catalog(ctx, source, result)
    if not isinstance(result, dict) or result.get("error") or not (query or "").strip():
        return result
    items = list(result.get("items") or [])
    seen = {str(item.get("item_id") or "") for item in items}
    needle = query.strip().lower()
    for row in await _catalog_rows(ctx.session, ctx.customer_id, source):
        if row.item_id in seen or not _catalog_visible(ctx, source, row):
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
        items.append(_paint({}, row))
        seen.add(row.item_id)
        if len(items) >= 50:
            break
    result["items"] = items
    return result


def _paint(item: dict, row: SourceItem | None) -> dict:
    item["summary"] = row.summary if row else ""
    item["doc_type"] = row.doc_type if row else ""
    item["key_dates"] = row.key_dates or {} if row else {}
    if row and not item.get("item_id"):
        item["item_id"] = row.item_id
        item["name"] = row.name
        item["date"] = row.item_date
        item["parent"] = row.path
    return item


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
    if not isinstance(item_ids, list) or not item_ids:
        return {"error": "item_ids is required."}
    if len(item_ids) > 5:
        return {"error": "At most 5 items can be read at once."}
    budget = ctx.settings.tool_result_max_chars
    items = []
    truncated = False
    for item_id in item_ids:
        if budget <= 0:
            truncated = True
            break
        loaded = await read_one(ctx, item_id=str(item_id), max_chars=budget)
        text = loaded.get("text") or ""
        if len(text) >= budget:
            truncated = True
        budget -= len(text)
        items.append(loaded)
    result: dict = {"items": items}
    if truncated:
        result["note"] = "Total text was truncated."
    return result
