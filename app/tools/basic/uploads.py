"""Uploaded-file implementations of the five basic tools."""

from __future__ import annotations

from sqlalchemy import select

from app.core.types import ToolContext
from app.db.models import UploadedItem
from app.tools.basic.common import clamp, date_ok, matches_text, page, page_offset


async def search_items(
    ctx: ToolContext,
    query: str,
    date_from: str | None = None,
    date_to: str | None = None,
    item_type: str | None = None,
    parent: str | None = None,
    author: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
) -> dict:
    rows = await _rows(ctx)
    words = query.lower()
    matched = [row for row in rows if words in f"{row['name']} {row['text']}".lower() and _filters(row, date_from, date_to, item_type, parent, author)]
    return page(matched, page_offset(cursor), clamp(limit, 10, 50))


async def list_items(
    ctx: ToolContext,
    date_from: str | None = None,
    date_to: str | None = None,
    item_type: str | None = None,
    parent: str | None = None,
    author: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
) -> dict:
    rows = await _rows(ctx)
    matched = [row for row in rows if _filters(row, date_from, date_to, item_type, parent, author)]
    return page(matched, page_offset(cursor), clamp(limit, 25, 100))


async def read_item(ctx: ToolContext, item_id: str, max_chars: int | None = None) -> dict:
    result = await ctx.session.execute(
        select(UploadedItem).where(
            UploadedItem.customer_id == ctx.customer_id,
            UploadedItem.id == item_id,
        )
    )
    row = result.scalar_one_or_none()
    if row is None:
        return {"error": "Upload not found."}
    if not _owner_ok(ctx, row.author):
        return {"error": "Upload not found."}
    return {
        "source": "uploads",
        "item_id": row.id,
        "name": row.name,
        "item_type": row.item_type,
        "author": row.author,
        "date": row.item_date,
        "text": (row.text or "")[: max_chars or 15000],
    }


async def _rows(ctx: ToolContext) -> list[dict]:
    result = await ctx.session.execute(
        select(UploadedItem).where(UploadedItem.customer_id == ctx.customer_id).order_by(UploadedItem.created_at.desc())
    )
    rows = []
    for row in result.scalars().all():
        if not _owner_ok(ctx, row.author):
            continue
        rows.append(
            {
                "item_id": row.id,
                "name": row.name,
                "text": row.text or "",
                "date": row.item_date,
                "item_type": row.item_type,
                "author": row.author,
                "parent": row.parent,
            }
        )
    return rows


def _filters(row: dict, date_from, date_to, item_type, parent, author) -> bool:
    if item_type and (row.get("item_type") or "") != item_type:
        return False
    if parent and (row.get("parent") or "") != parent:
        return False
    if author and author.lower() not in (row.get("author") or "").lower():
        return False
    return date_ok(row.get("date"), date_from, date_to)


def _owner_ok(ctx: ToolContext, author: str | None) -> bool:
    if not ctx.permissions.enforce_customer_scope:
        return True
    from app.core.permissions import scoped_customer_id

    buyer, error = scoped_customer_id(ctx, None)
    if error or not buyer:
        return False
    return (author or "") == buyer


def matches(row: dict, words: str) -> bool:
    return matches_text(row, words)
