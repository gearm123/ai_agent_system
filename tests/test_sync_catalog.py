"""Sync builds a catalog and a source map, and skips files that did not change."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.registry import Registry
from app.core.types import ToolContext, AgentPermissions
from app.db.models import Job, KnowledgeChunk, SourceItem, SourceMap, SourceSync
from app.knowledge.sync import _drive_plan, sync_customer
from app.tools import register_all
from tests.conftest import make_settings
from tests.fakes import FakeGemini
from tests.fixtures.library import INVOICE_101, drive_files
from tests.support.drive import MemoryDrive, install
from tests.support.factory import seed_companies


class CatalogGemini(FakeGemini):
    async def structured_extract(self, **kwargs):
        self.extract_calls.append(kwargs)
        prompt = kwargs.get("prompt") or ""
        name = ""
        for line in prompt.splitlines():
            if line.startswith("Name:"):
                name = line.split(":", 1)[1].strip().lower()
                break
        if "scan_0042" in name or kwargs.get("data"):
            summary = "Scanned Alumco invoice, file scan_0042.pdf."
            doc_type = "invoice"
            orgs = ["Alumco Ltd"]
        elif name.startswith("quote"):
            summary = "Supplier quote."
            doc_type = "quote"
            orgs = []
        elif name.startswith("contract"):
            summary = "Contract with renewal and notice dates."
            doc_type = "contract"
            orgs = []
        elif name.startswith("returns") or name.startswith("vacation"):
            summary = "Company policy."
            doc_type = "policy"
            orgs = []
        else:
            summary = "Supplier invoice."
            doc_type = "invoice"
            orgs = ["Alumco Ltd"] if "Alumco" in prompt else []
        return {
            "summary": summary,
            "doc_type": doc_type,
            "organizations": orgs,
            "people": [],
            "document_numbers": ["557"] if "557" in prompt else [],
            "issue_date": "2026-02-14" if "557" in prompt else "",
            "due_date": "",
            "start_date": "",
            "end_date": "",
            "description": "Folder of supplier documents.",
        }


@pytest.mark.asyncio
async def test_enabling_a_source_queues_an_initial_sync(api):
    client, application = api
    saved = await client.put(
        "/customers/north",
        headers={"X-API-Key": "test-key"},
        json={"name": "North", "agents": ["office-assistant"], "sources": ["uploads"]},
    )
    assert saved.status_code == 200
    async with application.state.session_factory() as session:
        jobs = list(
            (
                await session.execute(
                    select(Job).where(Job.customer_id == "north", Job.kind == "sync_knowledge")
                )
            ).scalars()
        )
        status = await session.get(SourceSync, ("north", "uploads"))
    assert jobs
    assert jobs[0].payload["source"] == "uploads"
    assert status.status == "pending"


@pytest.mark.asyncio
async def test_sync_catalogs_changes_and_deletes(session, monkeypatch):
    await seed_companies(session)
    files = drive_files()
    files.append(
        {
            "id": "secret-payroll",
            "name": "payroll.txt",
            "folder": "Payroll",
            "folder_id": "folder-secret",
            "mimeType": "text/plain",
            "modifiedTime": "2026-03-01T10:00:00Z",
            "text": "Salaries",
            "data": b"Salaries",
        }
    )
    files.append(
        {
            "id": "plant-photo",
            "name": "plant.jpg",
            "folder": "Invoices",
            "folder_id": "folder-invoices",
            "mimeType": "image/jpeg",
            "size": "1200",
            "modifiedTime": "2026-03-01T10:00:00Z",
            "data": b"jpeg",
        }
    )
    files.append(
        {
            "id": "huge-archive",
            "name": "archive.pdf",
            "folder": "Invoices",
            "folder_id": "folder-invoices",
            "mimeType": "application/pdf",
            "size": str(9 * 1024 * 1024),
            "modifiedTime": "2026-03-01T10:00:00Z",
            "text": "Too large to read.",
            "data": b"Too large to read.",
        }
    )
    MemoryDrive.reset(files)
    install(monkeypatch)
    gemini = CatalogGemini([])
    settings = make_settings(semantic_search_enabled=False)
    first = await sync_customer(session, settings, gemini, "acme_test", "drive")
    assert first["sources"]["drive"]["processed"] >= 1
    assert first["sources"]["drive"]["changed"] == 0
    assert first["sources"]["drive"]["chunks"] == 0
    assert gemini.embed_calls == []
    rows = list(
        (
            await session.execute(select(SourceItem).where(SourceItem.customer_id == "acme_test"))
        ).scalars()
    )
    by_name = {row.name: row for row in rows}
    assert by_name["invoice_557.txt"].doc_type == "invoice"
    assert "557" in (by_name["invoice_557.txt"].entities or {}).get("numbers", [])
    assert by_name["scan_0042.pdf"].summary.startswith("Scanned Alumco")
    scan_call = next(call for call in gemini.extract_calls if "scan_0042" in (call.get("prompt") or "") or call.get("data"))
    assert scan_call.get("data")
    assert "Name:" in gemini.extract_calls[0]["prompt"]
    assert len(gemini.extract_calls[0]["prompt"]) < 8000
    stored = await session.get(SourceMap, ("acme_test", "drive"))
    assert stored.body["folders"]
    assert any(folder["path"] == "Invoices" for folder in stored.body["folders"])
    assert stored.body["recent"]
    embeds_after_first = len(gemini.embed_calls)
    extracts_after_first = len(gemini.extract_calls)
    second = await sync_customer(session, settings, gemini, "acme_test", "drive")
    assert second["sources"]["drive"]["changed"] == 0
    assert len(gemini.embed_calls) == embeds_after_first
    assert len(gemini.extract_calls) == extracts_after_first
    for item in MemoryDrive.files:
        if item["id"] == "inv-101":
            item["text"] = INVOICE_101 + "\nAmended total note."
            item["data"] = item["text"].encode()
    third = await sync_customer(session, settings, gemini, "acme_test", "drive")
    assert len(gemini.extract_calls) > extracts_after_first
    assert len(gemini.embed_calls) == embeds_after_first
    assert third["sources"]["drive"]["chunks"] == 0
    MemoryDrive.files = [item for item in MemoryDrive.files if item["id"] != "inv-102"]
    fourth = await sync_customer(session, settings, gemini, "acme_test", "drive")
    assert fourth["sources"]["drive"]["removed"] == 1
    gone = await session.get(SourceItem, ("acme_test", "drive", "inv-102"))
    assert gone is None
    chunks = await session.execute(select(KnowledgeChunk).where(KnowledgeChunk.item_id == "inv-102"))
    assert chunks.scalars().all() == []
    status = await session.get(SourceSync, ("acme_test", "drive"))
    assert status.status == "ready"
    assert status.processed >= 1
    hidden = await session.get(SourceItem, ("acme_test", "drive", "secret-payroll"))
    assert hidden is None
    photo = await session.get(SourceItem, ("acme_test", "drive", "plant-photo"))
    archive = await session.get(SourceItem, ("acme_test", "drive", "huge-archive"))
    assert photo is not None and photo.summary == "" and photo.doc_type == "photo"
    assert archive is not None and archive.summary == "" and archive.size_bytes == 9 * 1024 * 1024
    assert all("payroll" not in (call.get("prompt") or "").lower() for call in gemini.extract_calls)
    assert all("plant.jpg" not in (call.get("prompt") or "") for call in gemini.extract_calls)
    assert all("archive.pdf" not in (call.get("prompt") or "") for call in gemini.extract_calls)


@pytest.mark.asyncio
async def test_an_empty_listing_keeps_the_catalog(session, monkeypatch):
    await seed_companies(session)
    session.add(
        SourceItem(
            customer_id="acme_test",
            source="drive",
            item_id="keep",
            name="keep.txt",
            summary="A kept file.",
            doc_type="other",
        )
    )
    await session.commit()
    monkeypatch.setattr("app.knowledge.sync._drive_plan", lambda settings: ([], False))
    report = await sync_customer(session, make_settings(), CatalogGemini([]), "acme_test", "drive")
    assert report["sources"]["drive"]["removed"] == 0
    assert report["sources"]["drive"]["items"] == 0
    kept = await session.get(SourceItem, ("acme_test", "drive", "keep"))
    assert kept is not None
    status = await session.get(SourceSync, ("acme_test", "drive"))
    assert status.status == "failed"


@pytest.mark.asyncio
async def test_a_failed_file_does_not_stop_the_sync(session, monkeypatch):
    await seed_companies(session)
    class Flaky(MemoryDrive):
        def download(self, file_id, mime_type):
            if file_id == "inv-103":
                raise RuntimeError("network broke")
            return super().download(file_id, mime_type)

    MemoryDrive.reset(drive_files())
    monkeypatch.setattr("app.knowledge.sync.GoogleDriveClient", Flaky)
    gemini = CatalogGemini([])
    report = await sync_customer(session, make_settings(), gemini, "acme_test", "drive")
    assert report["sources"]["drive"]["failed"] >= 1
    assert report["sources"]["drive"]["processed"] >= 1
    status = await session.get(SourceSync, ("acme_test", "drive"))
    assert status.status == "partial"
    kept = await session.get(SourceItem, ("acme_test", "drive", "inv-557"))
    assert kept is not None


@pytest.mark.asyncio
async def test_search_items_finds_a_scan_by_its_summary(session, monkeypatch):
    await seed_companies(session)
    MemoryDrive.reset(drive_files())
    install(monkeypatch)
    gemini = CatalogGemini([])
    settings = make_settings(semantic_search_enabled=False)
    await sync_customer(session, settings, gemini, "acme_test", "drive")
    registry = Registry()
    register_all(registry)
    from app.companies import load_company, overlay

    company = await load_company(session, settings, "acme_test")
    bound = overlay(settings, company)
    ctx = ToolContext(
        agent_name="invoice-clerk",
        customer_id="acme_test",
        user_id="dana",
        conversation_id="c",
        run_id="r",
        settings=bound,
        session=session,
        permissions=AgentPermissions(drive_folders=["Invoices", "Drafts"]),
        context={},
        delegation_depth=0,
        gemini=gemini,
        registry=registry,
        agents={},
        data_sources=["drive"],
    )
    found = await registry.get("search_items_drive").implementation(ctx, query="Alumco invoice", source="drive")
    names = [item["name"] for item in found["items"]]
    assert "scan_0042.pdf" in names
    scan = next(item for item in found["items"] if item["name"] == "scan_0042.pdf")
    assert scan["doc_type"] == "invoice"
    assert "Alumco" in scan["summary"]
    knowledge = await registry.get("search_knowledge_drive").implementation(
        ctx, query="invoice 557 Alumco 48200"
    )
    assert knowledge["passages"] == []
    assert "No embeddings" in knowledge["note"]
    live = await registry.get("describe_source").implementation(ctx, source="drive", path="Invoices")
    assert any(folder["path"] == "Invoices" and folder["count"] for folder in live["folders"])
    denied = await registry.get("describe_source").implementation(ctx, source="drive", path="Payroll")
    assert "error" in denied
    other = await registry.get("describe_source").implementation(ctx, source="email")
    assert "error" in other


@pytest.mark.asyncio
async def test_connected_drive_without_a_folder_map_is_cataloged(session, monkeypatch):
    from app.agents.loader import load_agents
    from app.companies import current_company, load_company
    from app.db.repositories import save_customer, sync_agents
    from app.knowledge.catalog import sources_section

    await sync_agents(session)
    await save_customer(
        session,
        customer_id="open_drive",
        name="Open Drive",
        agents=["office-assistant"],
        sources=["drive"],
    )
    from app.db.models import CustomerConfig

    session.add(CustomerConfig(customer_id="open_drive", drive_scope="all"))
    await session.commit()
    MemoryDrive.reset(
        [
            {
                "id": "folder-research",
                "name": "Research",
                "folder_id": "root",
                "mimeType": "application/vnd.google-apps.folder",
                "modifiedTime": "2026-03-01T10:00:00Z",
            },
            {
                "id": "notes-1",
                "name": "field-notes.txt",
                "folder": "Research",
                "folder_id": "folder-research",
                "mimeType": "text/plain",
                "modifiedTime": "2026-03-01T10:00:00Z",
                "text": "Pump readings from the Haifa line.",
                "data": b"Pump readings from the Haifa line.",
            }
        ]
    )
    install(monkeypatch)
    gemini = CatalogGemini([])
    report = await sync_customer(session, make_settings(drive_scope="all", semantic_search_enabled=False), gemini, "open_drive", "drive")
    assert report["sources"]["drive"]["processed"] == 1
    assert report["sources"]["drive"]["chunks"] == 0
    assert gemini.extract_calls
    assert {call["model"] for call in gemini.extract_calls} == {"gemini-3.5-flash-lite"}
    assert gemini.embed_calls == []
    row = await session.get(SourceItem, ("open_drive", "drive", "notes-1"))
    assert row is not None
    assert row.path == "Research"
    assert row.summary
    assert row.content_hash
    company = await load_company(session, make_settings(), "open_drive")
    token = current_company.set(company)
    try:
        registry = Registry()
        register_all(registry)
        text = await sources_section(
            session,
            agent=load_agents(registry)["office-assistant"],
            customer_id="open_drive",
            sources=["drive"],
            context={},
        )
    finally:
        current_company.reset(token)
    assert "field-notes.txt" in text
    assert "Research" in text


@pytest.mark.asyncio
async def test_hanging_item_fails_and_the_run_finishes(session, monkeypatch):
    import asyncio

    from app.knowledge import sync as sync_module

    await seed_companies(session)
    MemoryDrive.reset(drive_files())
    install(monkeypatch)

    async def hang(*args, **kwargs):
        await asyncio.sleep(60)

    monkeypatch.setattr(sync_module, "describe_item", hang)
    monkeypatch.setattr(sync_module, "ITEM_TIMEOUT", 0.05)
    result = await sync_customer(session, make_settings(), CatalogGemini([]), "acme_test", "drive")
    assert result["sources"]["drive"]["failed"] >= 1
    status = await session.get(SourceSync, ("acme_test", "drive"))
    assert status.status in ("done", "failed")


@pytest.mark.asyncio
async def test_drive_without_folder_limits_syncs_the_account(session, monkeypatch):
    from app.db.repositories import save_customer, sync_agents

    await sync_agents(session)
    await save_customer(session, customer_id="no_limits", name="No Limits", agents=["office-assistant"], sources=["drive"])
    MemoryDrive.reset([])
    install(monkeypatch)
    settings = make_settings(semantic_search_enabled=False)

    await sync_customer(session, settings, CatalogGemini([]), "no_limits", "drive")
    status = await session.get(SourceSync, ("no_limits", "drive"))
    assert status.status == "partial"
    assert "no files" in status.error

    MemoryDrive.reset(
        [
            {"id": "old", "name": "old.txt", "folder_id": "deep", "text": "old", "modifiedTime": "2026-01-01T00:00:00Z"},
            {
                "id": "doc",
                "name": "Plan",
                "folder_id": "root-id",
                "mimeType": "application/vnd.google-apps.document",
                "text": "plan",
                "modifiedTime": "2026-03-01T00:00:00Z",
            },
            {
                "id": "sheet",
                "name": "Prices",
                "folder_id": "",
                "mimeType": "application/vnd.google-apps.spreadsheet",
                "text": "sku,price",
                "modifiedTime": "2026-02-01T00:00:00Z",
            },
        ]
    )
    report = await sync_customer(session, settings, CatalogGemini([]), "no_limits", "drive")
    assert report["sources"]["drive"]["processed"] == 3
    await session.refresh(status)
    assert status.status == "ready"
    assert not status.error

    monkeypatch.setattr("app.knowledge.sync.ACCOUNT_FILE_LIMIT", 2)
    entries, truncated = _drive_plan(settings)
    assert [entry["listing"]["item_id"] for entry in entries] == ["doc", "sheet"]
    assert truncated
