"""Company website implementations of the five basic tools."""

from __future__ import annotations

import asyncio
import re
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura

from app.core.types import ToolContext
from app.tools.basic.common import clamp, date_ok, page, page_offset
from app.tools.web import _is_public_url

PAGE_LIMIT = 8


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
    if item_type and item_type != "web_page":
        return {"items": []}
    pages = await _pages(ctx, parent)
    if isinstance(pages, dict):
        return pages
    words = query.lower()
    matched = [
        row
        for row in pages
        if date_ok(row.get("date"), date_from, date_to)
        and (words in (row.get("text") or "").lower() or words in (row.get("name") or "").lower())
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
    if item_type and item_type != "web_page":
        return {"items": []}
    pages = await _pages(ctx, parent)
    if isinstance(pages, dict):
        return pages
    matched = [row for row in pages if date_ok(row.get("date"), date_from, date_to)]
    return page(matched, page_offset(cursor), clamp(limit, 25, 100))


async def read_item(ctx: ToolContext, item_id: str, max_chars: int | None = None) -> dict:
    base = ctx.settings.company_website_url.strip()
    if not base or not urlparse(base).scheme:
        return {"error": "This company's website is not configured."}
    if urlparse(item_id).hostname != urlparse(base).hostname:
        return {"error": "That page is not on this company's website."}
    if not await asyncio.to_thread(_is_public_url, item_id):
        return {"error": "That URL is not allowed."}
    page_row = await _fetch(item_id)
    if page_row is None:
        return {"error": "Could not read that page."}
    limit = max_chars or 15000
    return {
        "source": "website",
        "item_id": page_row["item_id"],
        "name": page_row["name"],
        "item_type": "web_page",
        "text": (page_row.get("text") or "")[:limit],
    }


async def _pages(ctx: ToolContext, parent: str | None) -> list[dict] | dict:
    base = ctx.settings.company_website_url.strip()
    if not base or not urlparse(base).scheme:
        return {"error": "This company's website is not configured."}
    host = urlparse(base).hostname
    pending = [base]
    seen: set[str] = set()
    found: list[dict] = []
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        while pending and len(found) < PAGE_LIMIT:
            url = pending.pop(0)
            if url in seen or urlparse(url).hostname != host:
                continue
            if parent and parent not in url:
                continue
            if not await asyncio.to_thread(_is_public_url, url):
                continue
            seen.add(url)
            response = await client.get(url, headers={"User-Agent": "bot-system/0.1"})
            if response.status_code >= 400:
                continue
            raw = response.content[:1_000_000]
            text = trafilatura.extract(raw, url=url) or ""
            if text.strip():
                found.append(
                    {
                        "item_id": str(response.url),
                        "name": str(response.url),
                        "text": text,
                        "item_type": "web_page",
                        "parent": parent,
                    }
                )
            for link in re.findall(r'href=["\']([^"\']+)', raw.decode("utf-8", "ignore")):
                joined = urljoin(url, link)
                if joined not in seen:
                    pending.append(joined)
    return found


async def _fetch(url: str) -> dict | None:
    if not await asyncio.to_thread(_is_public_url, url):
        return None
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        response = await client.get(url, headers={"User-Agent": "bot-system/0.1"})
    if response.status_code >= 400:
        return None
    text = trafilatura.extract(response.content[:1_000_000], url=str(response.url)) or ""
    return {"item_id": str(response.url), "name": str(response.url), "text": text}
