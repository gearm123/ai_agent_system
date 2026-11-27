"""Shared limits and the meaning-search used by every source."""

from __future__ import annotations

from app.core.permissions import scoped_customer_id
from app.core.types import ToolContext
from app.knowledge.index import QUERY_TASK, search_chunks
from app.llm.gemini_client import GeminiNotConfigured

NOT_BUILT = "No embeddings have been built for this company yet."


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
    return {
        "item_id": row.get("item_id"),
        "name": row.get("name"),
        "date": row.get("date"),
        "item_type": row.get("item_type"),
        "author": row.get("author"),
        "parent": row.get("parent"),
    }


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
    result: dict = {"passages": passages}
    if not passages:
        result["note"] = NOT_BUILT
    return result


def _passage_allowed(ctx: ToolContext, row: dict) -> bool:
    if row["source"] == "drive":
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
