"""Synced company API records: implementations of the basic tools. Live values come from company_api_request."""

from __future__ import annotations

from sqlalchemy import select

from app.core.types import ToolContext
from app.db.models import CompanyRecord
from app.tools.basic.common import clamp, page, page_offset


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
    del author
    words = query.lower().split()
    matched = [
        row
        for row in await _rows(ctx, parent, date_from, date_to, item_type)
        if all(word in f"{row['name']}\n{row['text']}".lower() for word in words)
    ]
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
    del author
    return page(await _rows(ctx, parent, date_from, date_to, item_type), page_offset(cursor), clamp(limit, 25, 100))


async def read_item(ctx: ToolContext, item_id: str, max_chars: int | None = None) -> dict:
    row = await ctx.session.get(CompanyRecord, (ctx.customer_id, item_id))
    folders = ctx.permissions.record_folders
    if row is None or (folders is not None and row.path not in folders):
        return {"error": "Record not found."}
    return {
        "source": "company_records",
        "item_id": row.item_id,
        "name": row.name,
        "item_type": "other",
        "synced_at": row.updated_at.isoformat() if row.updated_at else "",
        "text": row.text[:200_000],
    }


async def _rows(ctx: ToolContext, parent: str | None, date_from, date_to, item_type) -> list[dict]:
    if date_from or date_to or (item_type and item_type != "other"):
        return []  # records carry no date or file type
    query = select(CompanyRecord).where(CompanyRecord.customer_id == ctx.customer_id)
    if ctx.permissions.record_folders is not None:
        query = query.where(CompanyRecord.path.in_(ctx.permissions.record_folders))
    if parent:
        query = query.where(CompanyRecord.path == parent.strip("/"))
    found = await ctx.session.scalars(query.order_by(CompanyRecord.item_id))
    return [
        {"item_id": row.item_id, "name": row.name, "text": row.text, "item_type": "other", "parent": row.path}
        for row in found
    ]
