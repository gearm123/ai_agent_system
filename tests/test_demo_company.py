"""The Sunset Realty mock dataset and the script that seeds the demo company."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.companies import load_company, overlay
from app.connectors import get_company_api, mock_realty
from app.core.write_paths import match_write
from app.core.write_policy import decide_write
from app.db.models import Base, Customer, CustomerAgent, CustomerConfig, CustomerSource, UploadedItem
from app.db.session import make_engine, make_session_factory
from app.knowledge.access import records_enabled
from scripts import seed_demo_company as demo
from tests.conftest import make_settings
from tests.test_onboarding import _session


@pytest.fixture(autouse=True)
def fresh_tables(monkeypatch):
    monkeypatch.setattr(mock_realty, "_TABLES", copy.deepcopy(mock_realty._TABLES))


def realty_api():
    return get_company_api(make_settings(company_api_dataset=mock_realty.REALTY_DATASET))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "resource,count,new",
    [("listings", 12, {"address": "1 New St"}), ("leads", 15, {"name": "Dana"}), ("agents", 4, {"name": "Sam"})],
)
async def test_records_can_be_listed_read_created_updated_and_deleted(resource, count, new):
    api = realty_api()
    rows = (await api.request("GET", f"/{resource}"))[resource]
    assert len(rows) == count
    assert await api.request("GET", f"/{resource}/{rows[0]['id']}") == rows[0]
    created = await api.request("POST", f"/{resource}", body=new)
    path = f"/{resource}/{created['id']}"
    changed = await api.request("PATCH", path, body={"phone" if resource != "listings" else "city": "x", "id": 1})
    assert changed["id"] == created["id"] and "x" in changed.values()
    assert all(changed[key] == value for key, value in new.items())
    assert await api.request("DELETE", path) == {"status": "deleted"}
    assert "error" in await api.request("GET", path)
    assert "error" in await api.request("POST", f"/{resource}", body={})


@pytest.mark.asyncio
async def test_search_and_filters():
    api = realty_api()
    found = (await api.request("GET", "/leads", params={"query": "olivia", "limit": 5}))["leads"]
    assert [row["id"] for row in found] == [301]
    listings = (await api.request("GET", "/listings", params={"city": "riverton", "status": "available"}))["listings"]
    assert [row["id"] for row in listings] == [104]


@pytest.mark.asyncio
async def test_the_datasets_stay_apart():
    assert "error" in await realty_api().request("GET", "/orders")
    default = get_company_api(make_settings())
    assert "error" in await default.request("GET", "/listings")
    assert not records_enabled(make_settings(company_api_dataset=mock_realty.REALTY_DATASET))
    assert records_enabled(make_settings())


@pytest.mark.asyncio
async def test_seeding_twice_leaves_one_demo_company(tmp_path):
    settings = make_settings(database_url=f"sqlite+aiosqlite:///{(tmp_path / 'demo.db').as_posix()}")
    engine = make_engine(settings)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    await demo.seed(settings)
    await demo.seed(settings)
    async with make_session_factory(engine)() as session:
        for model in (UploadedItem, CustomerAgent):
            assert await session.scalar(select(func.count()).select_from(model)) == 3
        assert list((await session.execute(select(CustomerSource.source))).scalars()) == ["uploads"]
        assert (await session.get(Customer, demo.COMPANY_ID)).name == "Sunset Realty"
        assert (await session.get(CustomerConfig, demo.COMPANY_ID)).secrets_enc == ""
        company = await load_company(session, settings, demo.COMPANY_ID)
    await engine.dispose()
    bound = overlay(settings, company)
    assert len((await get_company_api(bound).request("GET", "/listings"))["listings"]) == 12
    for method, path, expected in [("PATCH", "/leads/301", "auto"), ("POST", "/listings", "auto"), ("DELETE", "/leads/301", "approve")]:
        args = {"method": method, "path": path, "body": {}}
        assert decide_write(company, "company_api_request", args, "staff") == expected
        assert bool(match_write(company, "company_api_request", args)) == (method != "DELETE")


@pytest.mark.asyncio
async def test_only_a_platform_admin_creates_the_demo_company_and_may_repeat_it(api):
    client, application = api
    admin = await _session(application, "ada", "admin", None)
    assert (await client.post("/staff/onboarding/demo", headers=admin)).status_code == 403
    assert (await client.post("/staff/onboarding/demo")).status_code in {401, 403}
    async with application.state.session_factory() as session:
        assert await session.get(Customer, demo.COMPANY_ID) is None
    root = await _session(application, "root", "platform_admin", None)
    for _ in range(2):
        done = await client.post("/staff/onboarding/demo", headers=root)
        assert done.status_code == 200, done.text
        assert (done.json()["company_id"], done.json()["uploads"]) == (demo.COMPANY_ID, 3)
        assert done.json()["purposes"] == ["website", "admin", "internal"]


def test_the_instructions_match_the_onboarding_starter():
    starters = Path("web/src/pages/onboardingStarters.ts").read_text(encoding="utf-8")
    assert json.dumps(demo.EXTRA_INSTRUCTIONS)[1:-1] in starters
