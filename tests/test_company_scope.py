"""Company settings, access keys, uploads, and incremental sync stay on one company."""

from __future__ import annotations

import pytest

from app.companies import load_company, overlay
from app.db.models import KnowledgeChunk, SourceItem, UploadedItem
from app.knowledge.sync import sync_customer
from sqlalchemy import select


@pytest.mark.asyncio
async def test_companies_keep_separate_tokens(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    for customer_id, token in (("north", "north-token"), ("south", "south-token")):
        saved = await client.put(
            f"/customers/{customer_id}",
            headers=admin,
            json={"name": customer_id, "agents": ["office-assistant"]},
        )
        assert saved.status_code == 200
        configured = await client.put(
            f"/customers/{customer_id}/config",
            headers=admin,
            json={"description": f"{customer_id} plant", "company_api_token": token, "website_url": f"https://{customer_id}.example"},
        )
        assert configured.status_code == 200
        assert configured.json()["secrets"]["company_api_token"] is True
        assert "north-token" not in configured.text
        assert "south-token" not in configured.text

    async with application.state.session_factory() as session:
        north = await load_company(session, application.state.settings, "north")
        south = await load_company(session, application.state.settings, "south")
    assert north.company_api_token == "north-token"
    assert south.company_api_token == "south-token"
    assert overlay(application.state.settings, north).company_api_token == "north-token"
    assert overlay(application.state.settings, south).company_name == "south"
    assert overlay(application.state.settings, south).company_website_url == "https://south.example"


@pytest.mark.asyncio
async def test_upload_is_stored_for_the_key_company(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await client.put("/customers/plant", headers=admin, json={"name": "Plant", "agents": ["office-assistant"]})
    created = await client.post("/customers/plant/keys", headers=admin, json={"user_id": "dana"})
    key = {"X-API-Key": created.json()["key"]}
    response = await client.post(
        "/uploads",
        headers=key,
        files={"file": ("notes.txt", b"Valve spec for line 4.", "text/plain")},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "notes.txt"
    assert body["customer_id"] == "plant"
    async with application.state.session_factory() as session:
        row = await session.get(UploadedItem, body["item_id"])
        assert row is not None
        assert row.customer_id == "plant"
        assert "Valve spec" in row.text


class _Embed:
    def __init__(self) -> None:
        self.calls = 0

    async def embed(self, text: str, task_type: str | None = None) -> list[float]:
        self.calls += 1
        return [1.0, 0.0]


@pytest.mark.asyncio
async def test_sync_skips_unchanged_items_and_drops_deleted_ones(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await client.put(
        "/customers/plant",
        headers=admin,
        json={"name": "Plant", "agents": ["office-assistant"], "sources": ["uploads"]},
    )
    async with application.state.session_factory() as session:
        session.add(UploadedItem(id="keep", customer_id="plant", name="keep.txt", text="Unchanged text."))
        session.add(UploadedItem(id="gone", customer_id="plant", name="gone.txt", text="This file goes away."))
        await session.commit()
        embedder = _Embed()
        first = await sync_customer(session, application.state.settings, embedder, "plant")
        assert first["sources"]["uploads"]["processed"] == 2
        assert first["sources"]["uploads"]["chunks"] == 0
        assert embedder.calls == 0
        keep = await session.get(SourceItem, ("plant", "uploads", "keep"))
        assert keep is not None and keep.content_hash
        digest = keep.content_hash
        second = await sync_customer(session, application.state.settings, embedder, "plant")
        assert second["sources"]["uploads"]["changed"] == 0
        assert embedder.calls == 0
        await session.refresh(keep)
        assert keep.content_hash == digest
        gone = await session.get(UploadedItem, "gone")
        await session.delete(gone)
        await session.commit()
        third = await sync_customer(session, application.state.settings, embedder, "plant")
        assert third["sources"]["uploads"]["removed"] == 1
        chunks = await session.execute(select(KnowledgeChunk).where(KnowledgeChunk.item_id == "gone"))
        assert chunks.scalars().all() == []

    status = await client.get("/customers/plant/sync", headers=admin)
    assert status.status_code == 200
    uploads = next(row for row in status.json() if row["source"] == "uploads")
    assert uploads["status"] == "ready"
    assert uploads["removed"] == 1
