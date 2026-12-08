"""Several Company API connections per company, and the migrated single one."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.approvals import execute_approval
from app.core.changes import _subject
from app.core.types import AgentPermissions
from app.db.models import Approval, ChangeRecord, Conversation, CustomerConfig, Message
from app.db.repositories import add_message
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_change_decisions import _decide, _staff
from tests.test_write_policy import UPDATE, WRITE_PATHS, FakeApi, _api_agent

ROOT = Path(__file__).resolve().parents[1]
FIRST = "https://admin.test"


@pytest.fixture
def systems(monkeypatch) -> dict[str, FakeApi]:
    """One fake system per base URL, so a call that reaches the wrong one shows."""
    fakes: dict[str, FakeApi] = defaultdict(FakeApi)
    for module in ("app.core.changes", "app.tools.company_api"):
        monkeypatch.setattr(
            f"{module}.get_company_api", lambda settings: fakes[settings.company_api_base_url]
        )
    return fakes


async def _configured(application) -> dict:
    """A company as it was before: one live API in CustomerConfig, with write mappings and execute-then-review."""
    headers = await _staff(application)
    async with application.state.session_factory() as session:
        config = await session.get(CustomerConfig, "acme_test")
        config.company_api_mode, config.company_api_base_url = "live", FIRST
        config.company_api_guide = "Leads are under /leads."
        await session.commit()
    return headers


def _connection(name: str, **extra) -> dict:
    return {"name": name, "base_url": f"https://{name.lower()}.test", "token": f"key-{name}", "guide": f"{name} guide.",
            "paths": ["/leads"], "write_paths": WRITE_PATHS, **extra}


async def _add(client, headers, name: str, **extra) -> dict:
    done = await client.post("/staff/company-api/connections", headers=headers, json=_connection(name, **extra))
    assert done.status_code == 200, done.text
    return done.json()


async def _chat(client, application, headers, *calls: tuple[str, dict]):
    application.state.agents["office-assistant"] = replace(_api_agent(), permissions=AgentPermissions())
    gemini = FakeGemini([*(call_response(tool, args, f"w{n}") for n, (tool, args) in enumerate(calls)), text_response("Done.")])
    application.state.gemini = gemini
    created = await client.post("/staff/conversations", headers=headers, json={"agent_name": "office-assistant"})
    url = f"/staff/conversations/{created.json()['id']}/messages"
    sent = await client.post(url, headers=headers, json={"agent_name": "office-assistant", "message": "Do it"})
    assert sent.status_code == 200, sent.text
    thread = (await client.get(url, headers=headers)).json()
    return next((row for row in thread["messages"] if row["type"] == "changes"), None), gemini


@pytest.mark.asyncio
async def test_a_change_recorded_before_the_migration_still_reverts(api, systems):
    client, application = api
    headers = await _configured(application)
    await _add(client, headers, "Hubby")  # a second system must not catch the old record
    systems[FIRST] = FakeApi()
    systems[FIRST].lead["status"] = "won"
    async with application.state.session_factory() as session:
        chat = Conversation(customer_id="acme_test", agent_name="office-assistant", user_id="dana")
        session.add(chat)
        await session.flush()
        row = ChangeRecord(
            company_id="acme_test", conversation_id=chat.id, tool="company_api_request", method="PATCH", path="/leads/212",
            request_body={"status": "won"}, before={"lead": {"id": 212, "status": "new"}},
            after={"lead": {"id": 212, "status": "won"}}, reversible=True, revert_method="PATCH", revert_path="/leads/212",
        )
        session.add(row)
        await session.commit()
        message = await add_message(
            session, conversation_id=chat.id, run_id=None, role="model", type="changes",
            content={"items": [{"id": row.id, "summary": "lead 212", "reversible": True}]},
        )
    done = await _decide(client, headers, {"id": message.id}, "reject")
    assert done.json()["content"]["items"][0]["outcome"] == "reverted"
    assert systems[FIRST].lead["status"] == "new"
    assert systems["https://hubby.test"].writes == []


@pytest.mark.asyncio
async def test_the_single_api_behaves_as_before(api, systems):
    client, application = api
    headers = await _configured(application)
    message, gemini = await _chat(client, application, headers, ("company_api_request", UPDATE))
    assert message["content"]["items"][0]["summary"] == "lead 212: status new → contacted"
    assert (await _decide(client, headers, message, "reject")).status_code == 200
    assert systems[FIRST].lead["status"] == "new"
    settings = (await client.get("/staff/settings", headers=headers)).json()
    assert settings["company_api_connections"] == [] and settings["company_api_present"]
    assert "API guide (use api_" not in str(gemini.__dict__)


@pytest.mark.asyncio
async def test_two_connections_have_their_own_tools_guides_and_records(api, systems):
    client, application = api
    headers = await _configured(application)
    await _add(client, headers, "HubSpot")
    saved = await _add(client, headers, "Hub-Spot")
    assert [item["tool"] for item in saved["company_api_connections"]] == ["api_hubspot_request", "api_hub_spot_request"]
    assert saved["company_api_base_url"] == FIRST and saved["company_api_write_paths"]
    taken = await client.post("/staff/company-api/connections", headers=headers, json=_connection("hubspot"))
    assert taken.status_code == 400
    message, gemini = await _chat(
        client, application, headers, ("company_api_request", UPDATE), ("api_hubspot_request", UPDATE)
    )
    first, second = message["content"]["items"]
    assert first["summary"] == "lead 212: status new → contacted"
    assert second["summary"] == "HubSpot · lead 212: status new → contacted"
    sent = str(gemini.__dict__)
    assert "HubSpot guide." in sent and "Leads are under /leads." in sent and "api_hub_spot_request" in sent
    assert systems[FIRST].writes == systems["https://hubspot.test"].writes == [("PATCH", "/leads/212")]
    done = await _decide(client, headers, message, "reject")
    assert [item["outcome"] for item in done.json()["content"]["items"]] == ["reverted", "reverted"]
    assert systems[FIRST].lead["status"] == systems["https://hubspot.test"].lead["status"] == "new"
    assert systems["https://hub-spot.test"].writes == []


@pytest.mark.asyncio
async def test_removing_a_connection(api, systems):
    client, application = api
    headers = await _configured(application)
    added = await _add(client, headers, "HubSpot")
    message, _ = await _chat(client, application, headers, ("api_hubspot_request", UPDATE))
    gone = await client.delete(f"/staff/company-api/connections/{added['company_api_connections'][0]['id']}", headers=headers)
    assert gone.json()["company_api_connections"] == [] and gone.json()["company_api_base_url"] == FIRST
    done = await _decide(client, headers, message, "reject")
    assert done.json()["content"]["items"][0]["outcome"] == "cant_undo"
    assert systems[FIRST].writes == []
    # The tool name is never reused for another system.
    again = await _add(client, headers, "HubSpot")
    assert again["company_api_connections"][0]["tool"] == "api_hubspot_2_request"


@pytest.mark.asyncio
async def test_removing_the_first_connection_cuts_off_its_old_changes(api, systems):
    client, application = api
    headers = await _configured(application)
    message, _ = await _chat(client, application, headers, ("company_api_request", UPDATE))
    gone = await client.delete("/staff/company-api/connections/primary", headers=headers)
    assert gone.json()["company_api_present"] is False and not gone.json()["company_api_token_set"]
    next_one = await _add(client, headers, "Newer")
    assert next_one["company_api_base_url"] == "https://newer.test" and next_one["company_api_connections"] == []
    done = await _decide(client, headers, message, "reject")
    assert done.json()["content"]["items"][0]["outcome"] == "cant_undo"
    assert "https://newer.test" not in systems


@pytest.mark.asyncio
async def test_an_approval_on_an_additional_connection_runs_there(api, systems):
    client, application = api
    headers = await _configured(application)
    await _add(client, headers, "HubSpot")
    await _chat(client, application, headers, ("api_hubspot_request", {"method": "DELETE", "path": "/leads/7"}))
    async with application.state.session_factory() as session:
        approval = (await session.execute(select(Approval))).scalar_one()
        assert approval.action == "api_hubspot_request" and approval.status == "pending"
        done = await execute_approval(
            session, approval, decided_by="dana", registry=application.state.registry,
            settings=application.state.settings, gemini=None, agents=application.state.agents,
        )
    assert done.status == "executed", done.result
    assert systems["https://hubspot.test"].writes == [("DELETE", "/leads/7")]
    assert systems[FIRST].writes == []


@pytest.mark.asyncio
async def test_catalogs_sync_per_connection(session, monkeypatch):
    from app.companies import load_company
    from app.knowledge import records

    class Listing:
        def __init__(self, name):
            self.name = name

        async def request(self, method, path, params=None, body=None):
            return [{"id": 1, "name": self.name}]

    monkeypatch.setattr("app.knowledge.records.get_company_api", lambda settings: Listing(settings.company_api_base_url))
    from app.db.models import CompanyApiConnection
    from app.db.repositories import save_customer
    from tests.conftest import make_settings

    await save_customer(session, customer_id="two", name="two", agents=[], sources=[])
    catalog = [{"path": "/leads", "visitor_visible": True}]
    session.add(CustomerConfig(customer_id="two", company_api_mode="live", company_api_base_url=FIRST,
                               company_api_paths=["/leads"], company_api_catalogs=catalog))
    session.add(CompanyApiConnection(customer_id="two", slug="crm", name="CRM", base_url="https://crm.test",
                                     paths=["/leads"], catalogs=catalog))
    await session.commit()
    settings = make_settings()
    company = await load_company(session, settings, "two")
    bound = settings.model_copy(update={"company_api_mode": "live", "company_api_base_url": FIRST, "company_api_paths": ["/leads"]})
    items = await records.collect_company(bound, company)
    assert [item["item_id"] for item in items] == ["leads/1", "@crm/leads/1"]
    assert records.visitor_folders(records.company_catalogs(company)) == ["@crm/leads", "leads"]


def test_the_migration_names_the_existing_api_and_leaves_it_as_it_was(tmp_path):
    database = tmp_path / "migrate.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{database.as_posix()}"}

    def alembic(*args):
        done = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=env, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr[-2000:]

    alembic("upgrade", "059_meta_messaging")
    kept = ("company_api_base_url, company_api_guide, company_api_paths, company_api_write_paths, secrets_enc")
    with sqlite3.connect(database) as db:
        columns = {row[1]: row for row in db.execute("PRAGMA table_info(customer_configs)")}
        values = {name: "" for name, row in columns.items() if row[3] and row[4] is None}
        values.update(company_api_base_url="https://api.pipedrive.com", company_api_guide="Guide", company_api_paths='["/a"]',
                      company_api_write_paths='[{"method": "PATCH"}]', secrets_enc="sealed", smtp_port=587)
        for company_id, base in (("one", values["company_api_base_url"]), ("none", "")):
            db.execute("INSERT INTO customers (id, name, created_at) VALUES (?, ?, '2026-01-01')", (company_id, company_id))
            row = {**values, "customer_id": company_id, "company_api_base_url": base}
            db.execute(f"INSERT INTO customer_configs ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
        before = db.execute(f"SELECT {kept} FROM customer_configs ORDER BY customer_id").fetchall()
    alembic("upgrade", "head")
    with sqlite3.connect(database) as db:
        assert db.execute(f"SELECT {kept} FROM customer_configs ORDER BY customer_id").fetchall() == before
        named = db.execute("SELECT company_api_name, company_api_template FROM customer_configs ORDER BY customer_id").fetchall()
    assert named == [("", ""), ("Company API", "pipedrive")]


@pytest.mark.parametrize(("path", "label"), [
    ("/api/v2/activities/7", "activity 7"), ("/activities", "activity"), ("/companies/3", "company 3"),
    ("/addresses/2", "address 2"), ("/statuses/4", "status 4"), ("/status", "status"), ("/leads/212", "lead 212"),
    ("/branches/1", "branch 1"), ("/notes", "note"),
])
def test_labels_use_the_singular(path, label):
    assert _subject(path) == label


