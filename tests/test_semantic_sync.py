"""Website and Drive sync embeds text for search_knowledge, behind one switch."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.runner import run_agent
from app.db.models import KnowledgeChunk
from app.knowledge.index import replace_item_chunks
from app.knowledge.sync import backfill_embeddings, sync_customer
from tests.conftest import make_settings
from tests.fakes import FakeGemini, text_response
from tests.fixtures.library import INVOICE_101, drive_files
from tests.support.drive import MemoryDrive, install
from tests.support.factory import seed_companies
from tests.test_gemini_input import _agents, frozen  # noqa: F401
from tests.test_sync_catalog import CatalogGemini


async def _chunks(session, item_id: str) -> list[tuple[str, str]]:
    rows = await session.execute(
        select(KnowledgeChunk.id, KnowledgeChunk.text)
        .where(KnowledgeChunk.item_id == item_id)
        .order_by(KnowledgeChunk.chunk_index)
    )
    return [(row.id, row.text) for row in rows]


@pytest.mark.asyncio
async def test_sync_embeds_changed_items_only_and_drops_deleted_ones(session, monkeypatch):
    await seed_companies(session)
    MemoryDrive.reset(drive_files())
    install(monkeypatch)
    gemini = CatalogGemini([])
    settings = make_settings()
    first = await sync_customer(session, settings, gemini, "acme_test", "drive")
    assert first["sources"]["drive"]["chunks"] > 0
    changed_before = await _chunks(session, "inv-101")
    same_before = await _chunks(session, "inv-102")
    assert changed_before and same_before
    calls = len(gemini.embed_calls)
    second = await sync_customer(session, settings, gemini, "acme_test", "drive")
    assert second["sources"]["drive"]["chunks"] == 0
    assert len(gemini.embed_calls) == calls
    for item in MemoryDrive.files:
        if item["id"] == "inv-101":
            item["text"] = INVOICE_101 + "\nAmended total note."
            item["data"] = item["text"].encode()
    third = await sync_customer(session, settings, gemini, "acme_test", "drive")
    assert third["sources"]["drive"]["changed"] == 1
    assert "Amended total note." in (await _chunks(session, "inv-101"))[-1][1]
    assert await _chunks(session, "inv-102") == same_before
    MemoryDrive.files = [item for item in MemoryDrive.files if item["id"] != "inv-102"]
    await sync_customer(session, settings, gemini, "acme_test", "drive")
    assert await _chunks(session, "inv-102") == []


@pytest.mark.asyncio
async def test_a_failed_embedding_counts_and_backfill_fills_it_in(session, monkeypatch):
    await seed_companies(session)
    MemoryDrive.reset(drive_files())
    install(monkeypatch)

    class Flaky(CatalogGemini):
        broken = True

        async def embed(self, text, task_type=None):
            if self.broken and "557" in text:
                raise RuntimeError("quota")
            return await super().embed(text, task_type)

    gemini = Flaky([])
    settings = make_settings()
    report = (await sync_customer(session, settings, gemini, "acme_test", "drive"))["sources"]["drive"]
    assert report["failed"] >= 1 and report["processed"] >= 1
    gemini.broken = False
    filled = (await backfill_embeddings(session, settings, gemini, "acme_test"))["sources"]["drive"]
    assert filled["items"] == report["failed"] and filled["failed"] == 0
    again = (await backfill_embeddings(session, settings, gemini, "acme_test"))["sources"]["drive"]
    assert again["items"] == 0


async def _request(session, **overrides):
    """What the office assistant is sent: tool declarations and the system instruction."""
    agents, registry = _agents()
    gemini = FakeGemini([text_response("Ok.")])
    await run_agent(
        session=session,
        agent=agents["office-assistant"],
        settings=make_settings(**overrides),
        registry=registry,
        gemini=gemini,
        agents=agents,
        customer_id="acme_test",
        user_id="dana",
        message="Where is the quality procedure?",
        task=None,
        context={},
        trigger="chat",
        conversation_id=None,
    )
    call = gemini.calls[0]
    tools = [(spec.name, spec.description, spec.parameters) for spec in call["declarations"]]
    return tools, call["system_instruction"]


@pytest.mark.asyncio
async def test_search_knowledge_needs_chunks_and_the_switch(session, frozen):
    await seed_companies(session)
    before_tools, before_prompt = await _request(session)
    assert not any(name.startswith("search_knowledge") for name, _, _ in before_tools)
    await replace_item_chunks(
        session,
        customer_id="acme_test",
        source="drive",
        item_id="file-1",
        item_name="Quality procedure.docx",
        folder="Knowledge",
        owner_id=None,
        pieces=[("Defective products are quarantined.", [1.0, 0.0])],
    )
    tools, prompt = await _request(session)
    assert [name for name, _, _ in tools if name.startswith("search_knowledge")] == ["search_knowledge_drive"]
    assert "Use search_items or find_in_item first." in prompt
    assert "A search_knowledge match only tells you where to look" in prompt
    off_tools, off_prompt = await _request(session, semantic_search_enabled=False)
    assert off_tools == before_tools
    assert off_prompt == before_prompt


@pytest.mark.asyncio
async def test_the_switch_off_skips_embedding(session, monkeypatch):
    await seed_companies(session)
    MemoryDrive.reset(drive_files())
    install(monkeypatch)
    gemini = CatalogGemini([])
    settings = make_settings(semantic_search_enabled=False)
    report = (await sync_customer(session, settings, gemini, "acme_test", "drive"))["sources"]["drive"]
    assert report["processed"] >= 1 and report["chunks"] == 0
    assert gemini.embed_calls == []
