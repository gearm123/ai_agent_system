"""Syncing and indexing record their Gemini cost, outside the usage limit."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.api.onboarding import _sync_cost_ils
from app.core import usage_limit
from app.core.monitoring import company_monitoring
from app.db.models import Customer, GeminiCall, SyncCost
from app.knowledge.sync import sync_customer
from app.llm.gemini_client import GeminiClient
from tests.conftest import make_settings
from tests.fixtures.library import drive_files
from tests.support.drive import MemoryDrive, install
from tests.support.factory import seed_companies

pytestmark = pytest.mark.asyncio


class Models:
    async def embed_content(self, *, model, contents, config):
        return SimpleNamespace(embeddings=[SimpleNamespace(values=[1.0, 0.0])])

    async def generate_content(self, *, model, contents, config):
        usage = SimpleNamespace(prompt_token_count=1000, candidates_token_count=100)
        parsed = {"summary": "A file.", "doc_type": "other", "overview": "Files."}
        return SimpleNamespace(parsed=parsed, usage_metadata=usage)


def metered_gemini(settings) -> GeminiClient:
    client = GeminiClient(settings)
    client._client = SimpleNamespace(aio=SimpleNamespace(models=Models()))
    return client


async def test_a_sync_records_its_cost_apart_from_the_usage_limit(session, monkeypatch):
    await seed_companies(session)
    MemoryDrive.reset(drive_files())
    install(monkeypatch)
    settings = make_settings()
    company = await session.get(Customer, "acme_test")
    company.monthly_limit_ils = 30
    await session.commit()

    await sync_customer(session, settings, metered_gemini(settings), "acme_test", "drive")

    rows = (await session.execute(select(SyncCost))).scalars().all()
    assert {(row.customer_id, row.kind, row.source) for row in rows} == {("acme_test", "sync", "drive")}
    assert {row.model for row in rows} == {settings.gemini_embedding_model, settings.gemini_summary_model}
    assert all(row.input_tokens > 0 and row.cost > 0 for row in rows)
    embedded = next(row for row in rows if row.model == settings.gemini_embedding_model)
    assert embedded.cost == pytest.approx(embedded.input_tokens * 0.15 / 1e6)
    total = sum(row.cost for row in rows)

    company = await session.get(Customer, "acme_test")
    assert (await usage_limit.current_usage(session, settings, company)).usage_usd == 0
    assert (await session.execute(select(GeminiCall))).scalars().all() == []
    shown = await _sync_cost_ils(session, "acme_test")
    assert shown == round(total * make_settings().ils_per_usd, 2)
    assert (await company_monitoring(session))["acme_test"]["sync_cost"] == pytest.approx(total, abs=1e-6)
