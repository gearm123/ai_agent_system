"""Company API catalogs synced into the knowledge base, on the Sunset Realty demo listings."""

from __future__ import annotations

import copy

import pytest
from sqlalchemy import select

from app.agents.loader import load_agents
from app.connectors import mock_realty
from app.core.runner import run_agent
from app.core.types import AgentPermissions, ToolContext
from app.db.models import CompanyRecord, CustomerConfig, CustomerSource, Job, KnowledgeChunk, SourceItem, SourceSync
from app.db.repositories import save_customer, sync_agents
from app.knowledge import records
from app.knowledge.sync import sync_customer
from tests.conftest import make_settings
from tests.fakes import FakeGemini, text_response

ADMIN = {"X-API-Key": "test-key"}
COMPANY = "sunset"


@pytest.fixture(autouse=True)
def demo(monkeypatch):
    tables = copy.deepcopy(mock_realty._TABLES)
    monkeypatch.setattr(mock_realty, "_TABLES", tables)
    return tables["listings"]


async def _company(session, **catalog) -> None:
    await sync_agents(session)
    await save_customer(session, customer_id=COMPANY, name="Sunset Realty", agents=["admin-assistant"], sources=[records.SOURCE])
    session.add(CustomerConfig(
        customer_id=COMPANY, company_api_mode="mock", company_api_dataset=mock_realty.REALTY_DATASET,
        company_api_paths=["/listings"], company_api_catalogs=[{"path": "/listings", **catalog}],
    ))
    await session.commit()


async def _sync(session) -> dict:
    report = await sync_customer(session, make_settings(), FakeGemini([]), COMPANY, records.SOURCE)
    return report["sources"][records.SOURCE]


async def _texts(session) -> dict[str, str]:
    rows = await session.scalars(select(CompanyRecord).execution_options(populate_existing=True))
    return {row.item_id: row.text for row in rows}


async def _ids(session, model) -> set[str]:
    return set(await session.scalars(select(model.item_id).where(model.customer_id == COMPANY)))


async def test_records_are_indexed_updated_and_dropped(session, demo):
    await _company(session)
    first = await _sync(session)
    assert first["items"] == 12 and first["failed"] == 0
    texts = await _texts(session)
    assert len(texts) == 12 and "address: 12 Harbor View Dr" in texts["listings/101"] and "price: 685000" in texts["listings/101"]
    assert await _ids(session, SourceItem) == await _ids(session, KnowledgeChunk) == set(texts)

    demo[101]["price"] = 650000
    del demo[102]
    second = await _sync(session)
    assert second["removed"] == 1 and second["changed"] == 1
    texts = await _texts(session)
    assert "price: 650000" in texts["listings/101"] and "listings/102" not in texts
    for model in (SourceItem, KnowledgeChunk):
        assert await _ids(session, model) == set(texts)
    chunk = await session.scalar(select(KnowledgeChunk.text).where(KnowledgeChunk.item_id == "listings/101"))
    assert "650000" in chunk


async def test_tools_search_and_read_the_synced_records(session):
    await _company(session)
    await _sync(session)
    from app.core.registry import Registry
    from app.tools import register_all

    registry = Registry()
    register_all(registry)
    ctx = ToolContext(
        agent_name="admin-assistant", customer_id=COMPANY, user_id=None, conversation_id="", run_id="",
        settings=make_settings(), session=session, permissions=AgentPermissions(), context={}, delegation_depth=0,
        gemini=FakeGemini([]), registry=registry, agents={}, data_sources=[records.SOURCE],
    )
    found = await registry.get("search_items_company_records").implementation(ctx, query="riverton for_rent")
    assert [item["item_id"] for item in found["items"]] == ["listings/109"]
    read = await registry.get("read_item_company_records").implementation(ctx, item_id="listings/109")
    assert "14 Station Row" in read["text"]


def _context(session, folders):
    from app.core.registry import Registry
    from app.tools import register_all

    registry = Registry()
    register_all(registry)
    return registry, ToolContext(
        agent_name="website-assistant", customer_id=COMPANY, user_id=None, conversation_id="", run_id="",
        settings=make_settings(), session=session, permissions=AgentPermissions(record_folders=folders), context={},
        delegation_depth=0, gemini=FakeGemini([]), registry=registry, agents={}, data_sources=[records.SOURCE],
    )


@pytest.mark.parametrize("visible", [True, False])
async def test_visitors_get_a_catalog_only_when_marked_visible(session, visible):
    await _company(session, visitor_visible=visible)
    await save_customer(session, customer_id=COMPANY, name="Sunset Realty", agents=["website-assistant"], sources=[records.SOURCE])
    await _sync(session)
    registry, _ = _context(session, None)
    agents = load_agents(registry)
    gemini = FakeGemini([text_response("Hello.")])
    await run_agent(
        session=session, agent=agents["website-assistant"], settings=make_settings(), registry=registry, gemini=gemini,
        agents=agents, customer_id=COMPANY, conversation_id=None, user_id=None, message="Anything in Riverton?",
        task=None, context={}, trigger="chat",
    )
    declared = {spec.name for spec in gemini.calls[0]["declarations"]}
    assert ("search_items_company_records" in declared) is visible
    assert ("Company records: connected" in gemini.calls[0]["system_instruction"]) is visible
    assert "company_api_request" not in declared


async def test_a_visitor_cannot_reach_a_hidden_catalog(session):
    await _company(session, visitor_visible=True)
    await _sync(session)
    hidden = {"item_id": "leads/1", "name": "Riverton lead (leads 1)", "path": "leads", "text": "riverton for_rent private"}
    await records.store_record(session, COMPANY, hidden)
    session.add(SourceItem(customer_id=COMPANY, source=records.SOURCE, item_id="leads/1", name=hidden["name"], path="leads"))
    session.add(KnowledgeChunk(
        customer_id=COMPANY, source=records.SOURCE, item_id="leads/1", chunk_index=0, item_name=hidden["name"],
        folder="leads", text=hidden["text"], embedding=[1.0],
    ))
    await session.commit()
    folders = records.visitor_folders([{"path": "/listings", "visitor_visible": True}, {"path": "/leads"}])
    registry, ctx = _context(session, folders)

    async def call(operation, **args):
        return await registry.get(f"{operation}_company_records").implementation(ctx, **args)

    for result in (
        await call("search_items", query="riverton"),
        await call("list_items", limit=100),
        await call("search_knowledge", query="riverton", top_k=15),
        await registry.get("describe_source").implementation(ctx, source=records.SOURCE),
    ):
        assert "leads" not in str(result) and "listings" in str(result)
    assert (await call("read_item", item_id="leads/1"))["error"] == "Record not found."
    assert "14 Station Row" in (await call("read_item", item_id="listings/109"))["text"]


async def test_paging_the_limit_and_a_failed_listing(session, demo, monkeypatch):
    class Paged:
        fail = False

        async def request(self, method, path, params=None, body=None):
            if self.fail:
                return {"error": "Company API returned 500"}
            start = (params["page"] - 1) * 5
            return {"data": list(demo.values())[start:start + 5]}

    api = Paged()
    monkeypatch.setattr(records, "get_company_api", lambda settings: api)
    await _company(session, page_param="page", max_records=8)
    assert (await _sync(session))["items"] == 8
    api.fail = True
    assert "500" in (await _sync(session))["error"]
    assert len(await _texts(session)) == 8


async def test_saving_catalogs_enables_the_source_and_clearing_removes_it(api):
    client, application = api
    factory = application.state.session_factory
    async with factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=["admin-assistant"])
        assert await session.get(CustomerSource, ("acme_test", records.SOURCE)) is None  # off until a catalog exists
        from app.db.models import User
        from app.staff.sessions import open_staff_session

        session.add(User(id="root", customer_id=None, name="Root", role="platform_admin", allowed_agents=[]))
        await session.commit()
        root = {"X-Staff-Session": await open_staff_session(session, user_id="root", customer_id="acme_test", platform_admin=True)}
    outside = {"company_api_paths": ["/listings"], "company_api_catalogs": [{"path": "/leads"}]}
    assert (await client.put("/staff/settings", json=outside, headers=root)).status_code == 400
    body = {"company_api_paths": ["/listings"], "company_api_catalogs": [{"path": "listings/"}]}
    saved = await client.put("/staff/settings", json=body, headers=root)
    assert saved.status_code == 200, saved.text
    assert saved.json()["company_api_catalogs"][0] == {
        "path": "/listings", "id_field": "", "page_param": "", "limit_param": "", "max_records": 1000,
        "visitor_visible": False,
    }
    shown = (await client.get("/staff/sources", headers=root)).json()["sources"]
    assert next(item for item in shown if item["source"] == records.SOURCE)["enabled"]
    async with factory() as session:
        jobs = await session.scalars(select(Job).where(Job.customer_id == "acme_test"))
        assert any((job.payload or {}).get("source") == records.SOURCE for job in jobs)
    cleared = await client.put("/staff/settings", json={"company_api_catalogs": []}, headers=root)
    assert cleared.status_code == 200, cleared.text
    async with factory() as session:
        assert await session.get(CustomerSource, ("acme_test", records.SOURCE)) is None
        assert await session.get(SourceSync, ("acme_test", records.SOURCE)) is None
