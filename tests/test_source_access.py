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
        assert "full content of one item" in one.description
        assert "several items at once" in many.description
        assert classic.parameters["properties"]["source"]["enum"] == [source]
        assert knowledge.parameters["properties"]["sources"]["items"]["enum"] == [source]


def test_agent_sources_become_named_tools_and_the_enum_is_only_those_sources():
    registry = Registry()
    register_all(registry)
    agents = load_agents(registry)
    office = visible_tools(agents["office-assistant"], ["drive", "uploads"])
    assert "search_items_drive" in office and "search_items_uploads" in office
    assert "search_knowledge_drive" in office and "read_items_drive" in office
    assert "list_items_uploads" in office
    assert "search_items_email" not in office
    names = visible_tools(agents["office-assistant"], ["drive"])
    specs = {spec.name: spec for spec in declarations_for(registry, names, ["drive"])}
    assert specs["search_items_drive"].parameters["properties"]["source"]["enum"] == ["drive"]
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


def test_an_empty_paycheck_search_also_tries_the_sender_and_hebrew():
    from app.tools.basic.gmail import broader_mail_queries

    assert broader_mail_queries("paycheck", "Yaron Davidi") == [
        ("", "Yaron Davidi", "sender only"),
        ("תלוש", "Yaron Davidi", "Hebrew term"),
        ("תלוש", None, "Hebrew term without the sender"),
    ]


def test_gmail_query_keeps_the_sender_out_of_the_keywords():
    from app.connectors.gmail import gmail_query

    assert gmail_query("תלוש", "Yaron Davidi", "2026-01-01", "2026-02-01", None) == (
        'תלוש from:"Yaron Davidi" after:2026/01/01 before:2026/02/02'
    )
    assert gmail_query("subject:payslip has:attachment", None, None, None, "INBOX") == (
        "subject:payslip has:attachment label:INBOX"
    )
