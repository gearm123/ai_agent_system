"""Bad characters are removed before storing, and one bad item never stops a sync. CI runs these on Postgres."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db.models import KnowledgeChunk, SourceItem, SourceSync
from app.knowledge import sync
from app.knowledge.sanitize import clean
from conftest import make_settings


class Gemini:
    async def embed(self, text, task_type=None):
        return [1.0, 0.0]


def test_clean_removes_invalid_characters_everywhere():
    dirty = {"a\x00": ["x\x00y\x07\ud800", "tab\tline\r\n"], "image": b"\x00"}
    assert clean(dirty) == {"a": ["xy", "tab\tline\r\n"], "image": b"\x00"}


def _page(name, text="hello"):
    return {"item_id": name, "name": name, "text": text, "path": "/", "item_type": "web_page"}


async def _run(session, monkeypatch, items):
    async def collect(*args, **kwargs):
        return items

    monkeypatch.setattr(sync, "_collect", collect)
    return await sync._sync_source(session, make_settings(), Gemini(), "plant", "website")


async def _rows(session, model):
    result = await session.execute(select(model).where(model.customer_id == "plant").execution_options(populate_existing=True))
    return {row.item_id: row for row in result.scalars().all()}


@pytest.mark.parents("plant")
async def test_nul_text_is_stored_cleaned(session, monkeypatch):
    item = _page("a\x00", "be\x00fore")
    item.update(name="na\x00me", author="so\x00meone")
    result = await _run(session, monkeypatch, [item])
    assert (result["processed"], result["failed"]) == (1, 0)
    chunk = (await _rows(session, KnowledgeChunk))["a"]
    assert (chunk.text, chunk.item_name, chunk.author) == ("before", "name", "someone")
    assert (await _rows(session, SourceItem))["a"].name == "name"


@pytest.mark.parents("plant")
async def test_item_that_fails_to_flush_does_not_stop_the_sync(session, monkeypatch):
    real = sync.replace_item_chunks

    async def broken(db, **kwargs):
        if kwargs["item_id"] == "bad":
            db.add(KnowledgeChunk(customer_id="plant", source="website", item_id="bad", text=None))
            await db.flush()
        return await real(db, **kwargs)

    monkeypatch.setattr(sync, "replace_item_chunks", broken)
    result = await _run(session, monkeypatch, [_page("first"), _page("bad"), _page("last")])
    assert (result["processed"], result["failed"]) == (2, 1)
    items = await _rows(session, SourceItem)
    assert items["bad"].analysis_status == "failed" and items["bad"].analysis_reason
    assert items["last"].analysis_status == "analyzed"
    assert set(await _rows(session, KnowledgeChunk)) == {"first", "last"}
    row = await session.get(SourceSync, ("plant", "website"), populate_existing=True)
    assert (row.status, row.items, row.failed) == ("partial", 3, 1)
