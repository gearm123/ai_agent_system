import json

import pytest

from app.agents.loader import load_agents
from app.core.registry import Registry
from app.core.types import AgentPermissions
from app.db.models import Customer, CustomerSource, UploadedItem, UserSource
from app.knowledge.access import declarations_for, effective_sources, visible_tools
from app.knowledge.index import replace_item_chunks
from app.tools import register_all
from app.tools.basic import register
from tests.conftest import make_settings
from tests.test_tools import context


class _Embedder:
    def __init__(self) -> None:
        self.tasks: list[str] = []

    async def embed(self, text: str, *, task_type: str) -> list[float]:
        self.tasks.append(task_type)
        if "defective" in text:
            return [1.0, 0.0]
        return [0.0, 1.0]


def test_each_source_has_the_five_basic_tools():
    registry = Registry()
    register(registry)
    for source in ("drive", "email", "website", "uploads", "gmail", "google_calendar", "outlook_mail", "outlook_calendar"):
        knowledge = registry.get(f"search_knowledge_{source}")
        classic = registry.get(f"search_items_{source}")
        listing = registry.get(f"list_items_{source}")
        one = registry.get(f"read_item_{source}")
        many = registry.get(f"read_items_{source}")
        assert "Search company documents by meaning" in knowledge.description
        assert "keywords and filters" in classic.description
        assert "filters only" in listing.description
        assert "content of one item" in one.description
        assert "continue_from" in one.description
        assert "several items at once" in many.description
        assert "source" not in classic.parameters["properties"]
        assert "source" not in classic.parameters["required"]
        assert knowledge.parameters["properties"]["sources"]["items"]["enum"] == [source]


def test_agent_sources_become_named_tools_and_the_enum_is_only_those_sources():
    registry = Registry()
    register_all(registry)
    agents = load_agents(registry)
    assert "create_reminder" in agents["office-assistant"].tools
    assert "list_reminders" in agents["office-assistant"].tools
    office = visible_tools(agents["office-assistant"], ["drive", "uploads"])
    assert "search_items_drive" in office and "search_items_uploads" in office
    assert "search_knowledge_drive" in office and "read_items_drive" in office
    assert "list_items_uploads" in office
    assert "search_items_email" not in office
    names = visible_tools(agents["office-assistant"], ["drive"])
    specs = {spec.name: spec for spec in declarations_for(registry, names, ["drive"])}
    assert "source" not in specs["search_items_drive"].parameters["properties"]
    assert specs["search_knowledge_drive"].parameters["properties"]["sources"]["items"]["enum"] == ["drive"]
    assert "search_items_uploads" not in specs
    quiet = visible_tools(agents["customer-support"], [])
    assert "search_knowledge_drive" not in quiet


@pytest.mark.asyncio
async def test_company_and_user_narrow_the_agent_sources(session):
    session.add(Customer(id="plant", name="Plant"))
    session.add(CustomerSource(customer_id="plant", source="drive"))
    session.add(UserSource(user_id="ada", source="email"))
    await session.commit()
    registry = Registry()
    register_all(registry)
    office = load_agents(registry)["office-assistant"]
    company_only = await effective_sources(session, customer_id="plant", user_id="dana", agent=office)
    assert company_only == ["drive"]
    user_limited = await effective_sources(session, customer_id="plant", user_id="ada", agent=office)
    assert user_limited == []


@pytest.mark.asyncio
@pytest.mark.parents("plant")
async def test_smart_search_uses_chunks_built_in_advance(session):
    await replace_item_chunks(
        session,
        customer_id="plant",
        source="drive",
        item_id="file-1",
        item_name="Quality procedure.docx",
        folder="Knowledge",
        owner_id=None,
        pieces=[("Defective products are quarantined and reported the same day.", [1.0, 0.0])],
        item_type="docx",
    )
    await replace_item_chunks(
        session,
        customer_id="plant",
        source="drive",
        item_id="file-2",
        item_name="Invoice pile.pdf",
        folder="Invoices",
        owner_id=None,
        pieces=[("Defective products are quarantined and reported the same day.", [1.0, 0.0])],
        item_type="pdf",
    )
    embedder = _Embedder()
    registry = Registry()
    register(registry)
    ctx = context(
        make_settings(drive_folders_json='{"Knowledge":"folder-knowledge","Invoices":"folder-invoices"}'),
        session=session,
        gemini=embedder,
        customer_id="plant",
        data_sources=["drive"],
        permissions=AgentPermissions(drive_folders=["Knowledge"]),
    )
    result = await registry.get("search_knowledge_drive").implementation(
        ctx,
        query="what is our procedure for defective products?",
    )
    assert embedder.tasks == ["RETRIEVAL_QUERY"]
    assert result["passages"][0]["item_id"] == "file-1"
    assert all(item["item_id"] != "file-2" for item in result["passages"])


@pytest.mark.asyncio
async def test_smart_search_says_when_nothing_was_built(session):
    registry = Registry()
    register(registry)
    ctx = context(make_settings(), session=session, gemini=_Embedder(), data_sources=["email"])
    result = await registry.get("search_knowledge_email").implementation(ctx, query="mail about a late delivery")
    assert result["passages"] == []
    assert "No embeddings" in result["note"]


@pytest.mark.asyncio
@pytest.mark.parents("plant")
async def test_uploads_search_list_and_read(session):
    session.add(UploadedItem(
        id="up-1",
        customer_id="plant",
        name="Valve price list.pdf",
        item_type="pdf",
        parent="sales",
        author="Dana",
        item_date="2026-11-01",
        text="The industrial valve is 480 ILS.",
    ))
    session.add(UploadedItem(
        id="up-2",
        customer_id="plant",
        name="Old note.txt",
        item_type="txt",
        parent="sales",
        author="Dana",
        item_date="2026-01-01",
        text="Nothing about pumps here.",
    ))
    session.add(UploadedItem(
        id="up-3",
        customer_id="plant",
        name="Pump quote.pdf",
        item_type="pdf",
        parent="sales",
        author="Moshe",
        item_date="2026-11-02",
        text="Coolant pump quote.",
    ))
    await session.commit()
    registry = Registry()
    register(registry)
    ctx = context(make_settings(), session=session, customer_id="plant", data_sources=["uploads"])
    found = await registry.get("search_items_uploads").implementation(ctx, source="uploads", query="valve")
    assert [item["item_id"] for item in found["items"]] == ["up-1"]
    listed = await registry.get("list_items_uploads").implementation(
        ctx,
        source="uploads",
        parent="sales",
        author="Dana",
        limit=1,
    )
    assert len(listed["items"]) == 1
    assert listed["next_cursor"] == "1"
    read = await registry.get("read_items_uploads").implementation(ctx, source="uploads", item_ids=["up-1", "up-3"])
    assert [item["item_id"] for item in read["items"]] == ["up-1", "up-3"]
    too_many = await registry.get("read_items_uploads").implementation(
        ctx,
        source="uploads",
        item_ids=["1", "2", "3", "4", "5", "6"],
    )
    assert "At most 5" in too_many["error"]


@pytest.mark.asyncio
async def test_new_mail_and_calendar_sources_stay_quiet_until_configured(session):
    registry = Registry()
    register_all(registry)
    ctx = context(make_settings(), session=session, data_sources=["gmail", "google_calendar", "outlook_mail", "outlook_calendar"])
    gmail = await registry.get("search_items_gmail").implementation(ctx, source="gmail", query="invoice")
    calendar = await registry.get("list_items_google_calendar").implementation(ctx, source="google_calendar")
    outlook = await registry.get("search_items_outlook_mail").implementation(ctx, source="outlook_mail", query="invoice")
    outlook_calendar = await registry.get("read_item_outlook_calendar").implementation(ctx, source="outlook_calendar", item_id="evt-1")
    assert "not configured" in gmail["error"]
    assert "not configured" in calendar["error"]
    assert "not configured" in outlook["error"]
    assert "not configured" in outlook_calendar["error"]
    agents = load_agents(registry)
    triage = visible_tools(agents["email-triage"], ["email", "gmail", "outlook_mail"])
    assert "search_items_gmail" in triage and "read_item_outlook_mail" in triage
    office = visible_tools(agents["office-assistant"], ["google_calendar", "outlook_calendar"])
    assert "list_items_google_calendar" in office and "read_item_outlook_calendar" in office
    mail = {spec.name: spec for spec in declarations_for(registry, ["search_items_gmail"], ["gmail"])}
    description = mail["search_items_gmail"].description
    assert "sender only" in description
    assert "query" not in mail["search_items_gmail"].parameters["required"]
    assert mail["search_items_gmail"].parameters["properties"]["parent"]["description"] == "The folder."
    assert "pdf" in mail["search_items_gmail"].parameters["properties"]["item_type"]["enum"]
    assert "notebook" in mail["search_items_gmail"].parameters["properties"]["item_type"]["enum"]
    assert (
        mail["search_items_gmail"].parameters["properties"]["item_type"]["description"]
        == "Leave empty unless the user asks for a specific file type."
    )
    assert "use find_in_item instead" in registry.get("read_item_gmail").description
    from app.core.schema_validate import filter_and_validate

    assert filter_and_validate(mail["search_items_gmail"].parameters, {"query": "apartment"}) == {"query": "apartment"}


def test_an_empty_paycheck_search_also_tries_the_sender_and_hebrew():
    from app.tools.basic.gmail import broader_mail_queries

    assert broader_mail_queries("paycheck", "Yaron Davidi") == [
        ("", "Yaron Davidi", "sender only"),
        ("תלוש", "Yaron Davidi", "Hebrew term"),
        ("תלוש", None, "Hebrew term without the sender"),
    ]


def test_search_ranks_name_and_summary_above_full_text():
    from app.knowledge.basic_schema import DESCRIPTIONS
    from app.tools.basic.common import _rank_matches

    assert "retry with synonyms and Hebrew terms" in DESCRIPTIONS["search_items"]
    assert DESCRIPTIONS["find_in_item"] == (
        "Use short terms as they appear in the file, e.g. lr, learning_rate, loss, criterion."
    )
    ranked = _rank_matches(
        "apartment",
        [
            {"name": "circuits.pdf", "summary": ""},
            {"name": "apartment-lease.pdf", "summary": ""},
            {"name": "notes.txt", "summary": "An apartment inventory", "_from_catalog": True},
        ],
    )
    assert [item["matched_because"] for item in ranked] == [
        "Matched in the name.",
        "Matched in the summary.",
        "Matched only in the full text.",
    ]
    assert "_from_catalog" not in ranked[0]
    from app.tools.basic.common import WEAK_MATCHES, annotate_search

    hinted = annotate_search({"items": [{"name": "a.pdf", "matched_because": "Matched only in the full text."}]})
    assert hinted["note"] == WEAK_MATCHES
    assert "note" not in annotate_search({"items": [{"name": "lease.pdf", "matched_because": "Matched in the name."}]})


def test_drive_catalog_opens_every_in_scope_document():
    from app.knowledge.sync import _select_reads

    plan = []
    for index in range(25):
        plan.append({"meta": {"id": f"doc-{index}", "name": f"notes-{index}.txt", "mimeType": "text/plain", "size": "100", "parents": ["folder"]}})
    plan.append({"meta": {"id": "zip", "name": "bundle.zip", "mimeType": "application/zip", "size": "100", "parents": ["folder"]}})
    plan.append({"meta": {"id": "huge", "name": "huge.pdf", "mimeType": "application/pdf", "size": str(9 * 1024 * 1024), "parents": ["folder"]}})
    plan.append({"meta": {"id": "bigdocx", "name": "notes.docx", "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "size": str(9 * 1024 * 1024), "parents": ["folder"]}})
    _select_reads(plan, {"folder": "Notes"}, set())
    opened = [entry["meta"]["id"] for entry in plan if entry["analyze"]]
    assert opened == [f"doc-{index}" for index in range(25)] + ["huge", "bigdocx"]
    assert all(not entry["analyze"] for entry in plan if entry["meta"]["id"] == "zip")
    from app.knowledge.sync import CONTENT_BYTES, _extracted_text_too_big

    assert _extracted_text_too_big("huge.pdf", "application/pdf", "a" * (CONTENT_BYTES + 1))
    assert not _extracted_text_too_big("huge.pdf", "application/pdf", "short text")
    assert not _extracted_text_too_big("bundle.zip", "application/zip", "a" * (CONTENT_BYTES + 1))


def test_meaning_search_is_omitted_until_a_source_has_embeddings():
    from app.knowledge.access import without_unindexed_knowledge

    assert without_unindexed_knowledge(
        ["search_knowledge_drive", "search_items_drive", "search_knowledge_gmail"],
        {"gmail"},
    ) == ["search_items_drive", "search_knowledge_gmail"]


def test_find_in_text_returns_context_around_the_match():
    from app.tools.basic.common import find_in_text

    text = "\n".join(["alpha", "beta", "learning rate 1e-4", "gamma", "delta"])
    matches = find_in_text(text, "1e-4", 1)
    assert matches == [{"line": 3, "terms": 2, "excerpt": "beta\nlearning rate 1e-4\ngamma"}]
    ranked = find_in_text("loss only\nloss and criterion\n", "loss criterion", 0)
    assert [item["line"] for item in ranked] == [2, 1]
    assert [item["terms"] for item in ranked] == [2, 1]
    assert find_in_text("lr = 1e-4\nnothing\n", r"lr\s*=", 0, regex=True)[0]["line"] == 1
    assert find_in_text("learning rate\n", "learning_rate", 0) == []
    lines = [f"line {index}" for index in range(25)]
    lines[12] = "lr = 1"
    window = find_in_text("\n".join(lines), "lr")[0]["excerpt"].splitlines()
    assert window[0] == "line 2" and window[-1] == "line 22"
    notebook = "Code:\nprint('a')\n\nNote:\nlr = 1\nmore"
    cell = find_in_text(notebook, "lr", notebook=True)[0]["excerpt"]
    assert cell.startswith("Note:") and "print" not in cell
    merged = find_in_text("Code:\nalpha lr\nbeta lr and loss\n", "lr loss", notebook=True)
    assert len(merged) == 1
    assert merged[0]["terms"] == 2
    paragraphs = "\n".join(["a" * 700, "b" * 3000 + " lr 5e-5 " + "c" * 3000, "d" * 700])
    long = find_in_text(paragraphs, "lr")[0]["excerpt"]
    assert "lr 5e-5" in long and len(long) <= 800
    from app.tools.basic.common import fit_find_result

    wide = fit_find_result({"matches": [{"line": index, "terms": 1, "excerpt": "x" * 500} for index in range(40)]})
    assert len(json.dumps(wide)) <= 8000
    assert wide["omitted"] > 0
    assert "matches omitted" in wide["note"]


def test_a_long_read_returns_the_next_offset():
    from app.tools.basic.common import finish_text

    paged = finish_text("a" * 2000, 0, 1300)
    assert len(paged["text"]) == 500
    assert paged["truncated"] is True
    assert paged["continue_from"] == 500
    assert paged["note"] == "PARTIAL: read characters 0–500 of at least 2000; say so or continue"
    assert paged["note"].count("PARTIAL:") == 1
    rest = finish_text("a" * 2000, paged["continue_from"], 800 + 2000)
    assert rest["text"] == "a" * 1500
    assert "truncated" not in rest
    whole = finish_text("a" * 1000, 0, 80000, reserve=0)
    assert whole["text"] == "a" * 1000
    assert "truncated" not in whole
    capped = finish_text("b" * 90000, 0, 80000, reserve=0)
    assert len(capped["text"]) == 80000
    assert capped["continue_from"] == 80000
    assert capped["total_characters"] == 90000


def test_a_notebook_keeps_cells_and_drops_outputs():
    import json

    from app.tools.documents import notebook_text

    payload = {
        "cells": [
            {"cell_type": "markdown", "source": ["# Data loading"]},
            {"cell_type": "code", "source": "drive.mount('/content/drive')\n", "outputs": [{"text": "mounted log " * 50}]},
        ]
    }
    text = notebook_text(json.dumps(payload).encode())
    assert "Data loading" in text
    assert "drive.mount" in text
    assert "mounted log" not in text
    colab = {
        "nbformat": 4,
        "cells": [
            {
                "cell_type": "code",
                "source": ["print('learning rate')\n"],
                "outputs": [{"output_type": "stream", "name": "stdout", "text": ["hidden output value\n"]}],
            }
        ],
    }
    colab_text = notebook_text(json.dumps(colab).encode())
    assert "learning rate" in colab_text
    assert "hidden output value" not in colab_text


def test_mail_summaries_use_the_snippet_and_dates_are_fixed():
    from app.knowledge.sync import _plain_entry, format_stamp

    assert format_stamp("Sun, 29 Nov 2026 15:00:57 +0000") == "2026-11-29 15:00"
    entry = _plain_entry({"item_type": "email", "name": "Welcome", "snippet": "Welcome"})
    assert entry["summary"] == ""
    real = _plain_entry({"item_type": "email", "name": "Welcome", "snippet": "Your account is ready."})
    assert real["summary"] == "Your account is ready."


def test_an_undated_calendar_list_names_its_range():
    from datetime import datetime
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo

    from app.tools.basic.google_calendar import _from_today

    ctx = SimpleNamespace(settings=SimpleNamespace(timezone="Asia/Jerusalem"))
    start, end = _from_today(ctx, "", None, None)
    today = datetime.now(ZoneInfo("Asia/Jerusalem")).date()
    assert start == today.isoformat()
    assert end > start


def test_gmail_catalog_is_the_newest_fifty_messages(monkeypatch):
    import app.knowledge.sync as sync

    calls = []

    class FakeGmail:
        def __init__(self, settings):
            self.settings = settings

        def configured(self):
            return True

        def search(self, query, author, date_from, date_to, label, limit, token):
            calls.append((query, author, date_from, date_to, label, limit, token))
            return [{"id": "m1", "snippet": "A short note"}], None

        def read(self, message_id):
            return {
                "subject": "Hello",
                "body": "A short note",
                "from": "ada@example.com",
                "date": "Sun, 29 Nov 2026 10:00:00 +0200",
                "snippet": "A short note",
            }

    monkeypatch.setattr("app.connectors.gmail.GmailClient", FakeGmail)
    items = sync._collect_gmail(type("Settings", (), {})())
    assert sync.GMAIL_LIMIT == 50
    assert calls == [("", None, None, None, None, 50, None)]
    assert [item["item_id"] for item in items] == ["m1"]


def test_gmail_query_keeps_the_sender_out_of_the_keywords():
    from app.connectors.gmail import gmail_query

    assert gmail_query("תלוש", "Yaron Davidi", "2026-01-01", "2026-02-01", None) == (
        'תלוש from:"Yaron Davidi" after:2026/01/01 before:2026/02/02'
    )
    assert gmail_query("subject:payslip has:attachment", None, None, None, "INBOX") == (
        "subject:payslip has:attachment label:INBOX"
    )


@pytest.mark.asyncio
async def test_a_folder_search_stays_in_that_folder_and_reports_the_real_one(session, monkeypatch):
    from app.db.models import SourceItem
    from tests.support.drive import MemoryDrive, install

    session.add(Customer(id="plant", name="Plant"))
    session.add(SourceItem(
        customer_id="plant", source="drive", item_id="nb",
        name="thesis_pipeline.ipynb", path="Colab Notebooks", summary="", doc_type="other",
    ))
    session.add(SourceItem(
        customer_id="plant", source="drive", item_id="doc",
        name="thesis_working.docx", path="My Drive", summary="", doc_type="docx",
    ))
    await session.commit()
    MemoryDrive.reset([
        {
            "id": "colab",
            "name": "Colab Notebooks",
            "mimeType": "application/vnd.google-apps.folder",
            "folder_id": "root",
        },
        {
            "id": "nb",
            "name": "thesis_pipeline.ipynb",
            "mimeType": "application/vnd.google.colaboratory",
            "folder_id": "colab",
            "text": "mask dataset",
        },
        {
            "id": "doc",
            "name": "thesis_working.docx",
            "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "folder_id": "root",
            "text": "mask dataset",
        },
    ])
    install(monkeypatch)
    registry = Registry()
    register(registry)
    ctx = context(
        make_settings(drive_scope="all"),
        session=session,
        customer_id="plant",
        data_sources=["drive"],
        registry=registry,
    )
    notebooks = await registry.get("search_items_drive").implementation(ctx, query="mask", parent="Colab Notebooks")
    mine = await registry.get("search_items_drive").implementation(ctx, query="mask", parent="My Drive")
    assert [item["name"] for item in notebooks["items"]] == ["thesis_pipeline.ipynb"]
    assert notebooks["items"][0]["parent"] == "Colab Notebooks"
    assert [item["name"] for item in mine["items"]] == ["thesis_working.docx"]
    assert mine["items"][0]["parent"] == "My Drive"


def test_an_unknown_item_id_lists_known_items_and_a_name_resolves():
    from app.tools.basic.common import resolve_against

    known = [{"name": "notes.ipynb", "item_id": "abc123456789", "source": "drive", "folder": "Colab Notebooks", "date": "2026-08-28"}]
    assert resolve_against("abc123456789", known) == ("abc123456789", None)
    assert resolve_against("notes.ipynb", known) == ("abc123456789", None)
    resolved, error = resolve_against("item_2026-08-28_notebook_3", known)
    assert resolved == ""
    assert error["error"] == "Unknown item_id. Known items in this conversation: notes.ipynb (abc123456789)"
    assert resolve_against("fresh-id", []) == ("fresh-id", None)


def test_drive_search_or_keeps_each_hebrew_and_english_term():
    from app.tools.basic.drive import _text_clause
    from tests.support.drive import _query_matches

    query = _text_clause("חשבונית OR invoice")
    assert "חשבונית" in query and "invoice" in query and " or " in query
    assert _query_matches({"name": "doc", "text": "חשבונית מס"}, query)
    assert _query_matches({"name": "invoice.pdf", "text": "total"}, query)
    assert not _query_matches({"name": "other", "text": "notes"}, query)


@pytest.mark.asyncio
async def test_a_weak_english_search_returns_both_term_sets():
    from types import SimpleNamespace

    from app.tools.basic.common import expand_weak_search

    queries: list[str] = []

    async def again(text: str) -> dict:
        queries.append(text)
        return {"items": [{"name": "פוליסה.pdf", "matched_because": "Matched in the name."}]}

    class Lite:
        def __init__(self) -> None:
            self.queries: list[str] = []

        async def expand_terms(self, query: str):
            self.queries.append(query)
            return SimpleNamespace(text='["ביטוח רכב", "פוליסה"]', candidates=[], usage_metadata=None)

    lite = Lite()
    ctx = context(make_settings(), gemini=lite, run_id="", session=None)
    first = {"items": [{"name": "ticket.pdf", "matched_because": "Matched only in the full text."}]}
    result = await expand_weak_search(ctx, "car insurance", first, again)
    assert lite.queries == ["car insurance"]
    assert queries == ["ביטוח רכב OR פוליסה"]
    assert result["searches"][0]["terms"] == "car insurance"
    assert result["searches"][0]["items"][0]["name"] == "ticket.pdf"
    assert result["searches"][1]["terms"] == "ביטוח רכב OR פוליסה"
    assert result["searches"][1]["items"][0]["name"] == "פוליסה.pdf"
    assert result["expanded_terms"] == ["ביטוח רכב", "פוליסה"]


@pytest.mark.asyncio
async def test_a_hebrew_or_strong_search_is_not_expanded():
    from app.tools.basic.common import expand_weak_search

    async def again(text: str) -> dict:
        raise AssertionError(text)

    class Lite:
        async def expand_terms(self, query: str):
            raise AssertionError(query)

    ctx = context(make_settings(), gemini=Lite(), run_id="", session=None)
    weak = {"items": []}
    hebrew = await expand_weak_search(ctx, "ביטוח", weak, again)
    assert hebrew == weak
    strong = {"items": [{"name": "policy.pdf", "matched_because": "Matched in the name."}]}
    assert await expand_weak_search(ctx, "car insurance", strong, again) == strong
