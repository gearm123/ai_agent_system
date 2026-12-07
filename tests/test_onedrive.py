"""OneDrive and SharePoint sync and tools, against a fake Graph API."""

from __future__ import annotations

import io

import pytest
from sqlalchemy import select

from app.connectors.microsoft_drive import MicrosoftDriveClient
from app.db.models import CustomerSource, KnowledgeChunk, SourceItem, SourceSync
from app.knowledge import onedrive as plan_module
from app.knowledge.sync import sync_customer
from app.tools.basic import onedrive as tools
from tests.conftest import make_settings
from tests.support.factory import seed_companies
from tests.test_sync_catalog import CatalogGemini
from tests.test_tools import context

ME, LIB = "b!me", "b!lib"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def docx(text: str) -> bytes:
    from docx import Document

    document = Document()
    document.add_paragraph(text)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def xlsx() -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    book.active.append(["item", "qty"])
    book.active.append(["bolts", 12])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def pptx(text: str) -> bytes:
    from pptx import Presentation

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = text
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


class FakeGraph(MicrosoftDriveClient):
    """Drives with items, a change log for delta, and counters for what was fetched."""

    drives: dict = {}
    log: list = []
    shared: list = []
    calls: list = []
    blobs: dict = {}

    @classmethod
    def reset(cls) -> None:
        cls.drives = {ME: {"name": "OneDrive", "items": {}}, LIB: {"name": "Sales / Documents", "items": {}}}
        cls.log, cls.shared, cls.calls, cls.blobs = [], [], [], {}

    @classmethod
    def put(cls, drive: str, item_id: str, name: str, *, parent: str = "root", folder: bool = False, mime: str = "", size: int = 100,
            modified: str = "2026-03-01T10:00:00Z", data: bytes = b"", etag: str | None = None) -> None:
        row = {"id": item_id, "name": name, "lastModifiedDateTime": modified, "eTag": etag or f"{item_id}-{modified}",
               "size": size, "parentReference": {"id": parent, "driveId": drive},
               "createdBy": {"user": {"displayName": "Dana"}}}
        row["folder" if folder else "file"] = {} if folder else {"mimeType": mime}
        cls.drives[drive]["items"][item_id] = row
        cls.blobs[(drive, item_id)] = data
        cls.log.append((drive, row))

    @classmethod
    def remove(cls, drive: str, item_id: str) -> None:
        cls.drives[drive]["items"].pop(item_id)
        cls.log.append((drive, {"id": item_id, "deleted": {}}))

    def configured(self) -> bool:
        return True

    def my_drive(self) -> dict:
        return {"id": ME, "name": "OneDrive"}

    def libraries(self) -> list:
        return [{"id": LIB, "name": self.drives[LIB]["name"]}]

    def delta(self, drive_id, link=None, max_pages=25):
        self.calls.append(("delta", drive_id, link))
        start = int(link.rsplit("=", 1)[1]) if link else 0
        rows = [row for drive, row in self.log[start:] if drive == drive_id]
        if not link:  # a full listing: what exists now, plus the folders
            rows = list(self.drives[drive_id]["items"].values())
        return rows, f"https://graph.microsoft.com/v1.0/drives/{drive_id}/root/delta?token={len(self.log)}", True

    def newest_children(self, drive_id, item_id, limit):
        self.calls.append(("children", drive_id, item_id))
        rows = [row for row in self.drives[drive_id]["items"].values() if row["parentReference"]["id"] == item_id and "file" in row]
        return sorted(rows, key=lambda row: row["lastModifiedDateTime"], reverse=True)[:limit], len(rows) > limit

    def children(self, drive_id, item_id, limit, cursor=None):
        rows = [row for row in self.drives[drive_id]["items"].values() if row["parentReference"]["id"] == item_id]
        return rows[:limit], None

    def shared_with_me(self, limit=100):
        return list(self.shared)

    def metadata(self, drive_id, item_id):
        return self.drives[drive_id]["items"][item_id]

    def search(self, drive_id, text, limit):
        return [row for row in self.drives[drive_id]["items"].values() if "file" in row and text.lower() in row["name"].lower()]

    def download(self, drive_id, item_id):
        self.calls.append(("download", drive_id, item_id))
        return self.blobs[(drive_id, item_id)]

    def _get(self, path, params=None, search=False):
        assert path.endswith("/root")
        return {"id": "root"}


@pytest.fixture
def graph(monkeypatch):
    FakeGraph.reset()
    for target in ("app.knowledge.sync", "app.knowledge.onedrive", "app.tools.basic.onedrive"):
        monkeypatch.setattr(f"{target}.MicrosoftDriveClient", FakeGraph)
    monkeypatch.setattr("app.knowledge.sync.GraphClient", FakeGraph, raising=False)
    return FakeGraph


def settings_with(folders: dict | None = None, **extra):
    import json

    return make_settings(microsoft_folders_json=json.dumps(folders or {}), **extra)


def downloads(graph) -> list:
    return [call[2] for call in graph.calls if call[0] == "download"]


def test_without_limits_the_newest_files_of_every_library_and_shared_ones_are_listed(graph, monkeypatch):
    monkeypatch.setattr(plan_module, "LIMIT", 3)
    graph.put(ME, "f-docs", "Docs", folder=True)
    graph.put(ME, "a", "old.docx", parent="f-docs", mime=DOCX, modified="2026-01-01T00:00:00Z")
    graph.put(ME, "b", "mid.docx", parent="f-docs", mime=DOCX, modified="2026-02-01T00:00:00Z")
    graph.put(LIB, "c", "lib.xlsx", mime=XLSX, modified="2026-03-05T00:00:00Z")
    graph.shared = [{"id": "s1", "name": "shared.docx", "file": {"mimeType": DOCX}, "size": 5, "lastModifiedDateTime": "2026-03-09T00:00:00Z",
                     "parentReference": {"driveId": "b!other", "id": "x"}}]
    records, truncated, state, chosen = plan_module.plan(settings_with(), {})
    names = {record["meta"]["name"]: record for record in records}
    assert set(names) == {"shared.docx", "lib.xlsx", "mid.docx"} and truncated and chosen == {}
    assert names["mid.docx"]["folder"] == "Docs" and names["lib.xlsx"]["folder"] == "Sales / Documents"
    assert names["shared.docx"]["folder"] == "Shared with me" and names["lib.xlsx"]["meta"]["id"] == f"{LIB}:c"
    assert state["links"][ME].endswith("token=" + str(len(graph.log)))


def test_delta_reads_only_changes_and_unchanged_files_are_not_opened_again(graph):
    graph.put(ME, "a", "a.docx", mime=DOCX)
    graph.put(ME, "b", "b.docx", mime=DOCX)
    records, _t, state, _c = plan_module.plan(settings_with(), {})
    for record in records:
        state["synced"][record["key"]] = record["etag"]
    graph.calls.clear()
    graph.put(ME, "b", "b.docx", mime=DOCX, modified="2026-04-01T00:00:00Z")
    graph.put(ME, "c", "c.docx", mime=DOCX)
    records, _t, state, _c = plan_module.plan(settings_with(), state)
    assert [call for call in graph.calls if call[0] == "delta" and call[1] == ME][0][2] is not None  # continued from the link
    flags = {record["meta"]["name"]: record["unchanged"] for record in records}
    assert flags == {"a.docx": True, "b.docx": False, "c.docx": False}
    graph.remove(ME, "a")
    records, _t, state, _c = plan_module.plan(settings_with(), state)
    assert sorted(record["meta"]["name"] for record in records) == ["b.docx", "c.docx"]
    assert "b!me:a" not in state["synced"]


def test_folder_limits_list_only_the_direct_files_of_the_named_folders(graph):
    graph.put(LIB, "contracts", "Contracts", folder=True)
    graph.put(LIB, "inner", "Inner", parent="contracts", folder=True)
    graph.put(LIB, "k1", "deal.docx", parent="contracts", mime=DOCX)
    graph.put(LIB, "k2", "deep.docx", parent="inner", mime=DOCX)
    graph.put(LIB, "k3", "elsewhere.docx", mime=DOCX)
    graph.put(ME, "m1", "mine.docx", mime=DOCX)
    limits = {"Contracts": f"{LIB}:contracts", "Mine": "root"}
    records, _t, state, chosen = plan_module.plan(settings_with(limits), {})
    assert {record["meta"]["name"] for record in records} == {"deal.docx", "mine.docx"}
    assert {record["folder"] for record in records} == {"Contracts", "Mine"}
    assert chosen == {f"{LIB}:contracts": "Contracts", f"{ME}:root": "Mine"}
    assert not [call for call in graph.calls if call[0] == "delta"]  # limits list folders, not the whole drive
    changed = plan_module.plan(settings_with({"Contracts": f"{LIB}:contracts"}), state)[2]
    assert changed["signature"] != state["signature"] and not changed.get("links")


@pytest.mark.asyncio
async def test_sync_reads_documents_skips_media_and_size_and_keeps_unchanged(session, graph):
    await seed_companies(session)
    session.add(CustomerSource(customer_id="acme_test", source="onedrive"))
    await session.commit()
    graph.put(ME, "w", "quote.docx", mime=DOCX, data=docx("Quote 77 for bolts"), size=2000)
    graph.put(ME, "x", "stock.xlsx", mime=XLSX, data=xlsx(), size=2000)
    graph.put(ME, "p", "deck.pptx", mime=PPTX, data=pptx("Roadmap 2027"), size=2000)
    graph.put(ME, "t", "notes.txt", mime="text/plain", data=b"plain notes about valves", size=24)
    graph.put(ME, "v", "clip.mp4", mime="video/mp4", data=b"video", size=50)
    graph.put(ME, "z", "huge.pdf", mime="application/pdf", data=b"%PDF", size=20 * 1024 * 1024)
    graph.put(ME, "e", "empty.bin", mime="application/octet-stream", data=b"\x00", size=1)
    settings = settings_with(semantic_search_enabled=True)
    gemini = CatalogGemini([])
    first = (await sync_customer(session, settings, gemini, "acme_test", "onedrive"))["sources"]["onedrive"]
    assert first["items"] == 7 and first["failed"] == 0
    rows = {row.name: row for row in (await session.execute(select(SourceItem).where(SourceItem.source == "onedrive"))).scalars()}
    assert set(rows) == {"quote.docx", "stock.xlsx", "deck.pptx", "notes.txt", "clip.mp4", "huge.pdf", "empty.bin"}
    opened = downloads(graph)
    assert sorted(item for item in opened) == ["p", "t", "w", "x"]  # no media, nothing over 15 MB, no unknown type
    chunks = (await session.execute(select(KnowledgeChunk).where(KnowledgeChunk.source == "onedrive"))).scalars().all()
    text = " ".join(chunk.text for chunk in chunks)
    assert "Quote 77" in text and "bolts" in text and "Roadmap 2027" in text and "valves" in text
    assert {chunk.item_id for chunk in chunks} == {f"{ME}:{key}" for key in "wxpt"}
    state = (await session.get(SourceSync, ("acme_test", "onedrive"))).delta_state
    assert '"synced"' in state and f"{ME}:w" in state
    # Nothing changed: the files are listed again but none is opened.
    graph.calls.clear()
    second = (await sync_customer(session, settings, gemini, "acme_test", "onedrive"))["sources"]["onedrive"]
    assert second["removed"] == 0 and not downloads(graph)
    # One edit and one deletion.
    graph.put(ME, "w", "quote.docx", mime=DOCX, data=docx("Quote 78 revised"), size=2000, modified="2026-05-01T00:00:00Z")
    graph.remove(ME, "t")
    graph.calls.clear()
    third = (await sync_customer(session, settings, gemini, "acme_test", "onedrive"))["sources"]["onedrive"]
    assert downloads(graph) == ["w"] and third["removed"] == 1
    left = {row.item_id for row in (await session.execute(select(SourceItem).where(SourceItem.source == "onedrive"))).scalars()}
    assert f"{ME}:t" not in left and f"{ME}:w" in left


@pytest.mark.asyncio
async def test_a_failed_download_is_retried_next_time(session, graph):
    await seed_companies(session)
    session.add(CustomerSource(customer_id="acme_test", source="onedrive"))
    await session.commit()
    graph.put(ME, "w", "quote.docx", mime=DOCX, data=docx("Quote 77"), size=2000)
    original = FakeGraph.download
    FakeGraph.download = lambda self, drive, item: (_ for _ in ()).throw(RuntimeError("Graph returned 503"))
    try:
        broken = (await sync_customer(session, settings_with(), CatalogGemini([]), "acme_test", "onedrive"))["sources"]["onedrive"]
    finally:
        FakeGraph.download = original
    assert broken["failed"] == 1
    graph.calls.clear()
    fixed = (await sync_customer(session, settings_with(), CatalogGemini([]), "acme_test", "onedrive"))["sources"]["onedrive"]
    assert fixed["failed"] == 0 and downloads(graph) == ["w"]


@pytest.mark.asyncio
async def test_tools_search_list_and_read_and_respect_folder_limits(graph):
    graph.put(LIB, "contracts", "Contracts", folder=True)
    graph.put(LIB, "k1", "deal.docx", parent="contracts", mime=DOCX, data=docx("Renewal in March"))
    graph.put(LIB, "k3", "secret.docx", mime=DOCX, data=docx("Salaries"))
    graph.put(ME, "m1", "deal notes.docx", mime=DOCX, data=docx("mine"))
    open_ctx = context(settings_with())
    found = await tools.search_items(open_ctx, "deal")
    assert {item["name"] for item in found["items"]} == {"deal.docx", "deal notes.docx"}
    assert {item["item_id"] for item in found["items"]} == {f"{LIB}:k1", f"{ME}:m1"}
    top = await tools.list_items(open_ctx)
    assert [item["name"] for item in top["items"]] == ["deal notes.docx"]
    inside = await tools.list_items(open_ctx, parent=f"{LIB}:contracts")
    assert [item["name"] for item in inside["items"]] == ["deal.docx"]
    read = await tools.read_item(open_ctx, f"{LIB}:k1")
    assert read["text"] == "Renewal in March" and read["item_type"] == "docx" and read["source"] == "onedrive"
    limited = context(settings_with({"Contracts": f"{LIB}:contracts"}))
    assert [item["name"] for item in (await tools.search_items(limited, "deal"))["items"]] == ["deal.docx"]
    assert [item["name"] for item in (await tools.list_items(limited))["items"]] == ["deal.docx"]
    assert (await tools.list_items(limited, parent="Contracts"))["items"][0]["name"] == "deal.docx"
    assert "outside" in (await tools.list_items(limited, parent=ME + ":root"))["error"]
    assert "outside" in (await tools.read_item(limited, f"{LIB}:k3"))["error"]
    assert (await tools.read_item(limited, f"{LIB}:k1"))["text"] == "Renewal in March"
    big = graph.put(LIB, "big", "big.docx", mime=DOCX, size=16 * 1024 * 1024)
    assert "15 MB" in (await tools.read_item(open_ctx, f"{LIB}:big"))["error"]
