"""Connector templates, and a HubSpot-shaped API with its fields wrapped under "properties"."""

from __future__ import annotations

import copy
from dataclasses import replace
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import select

from app.connectors.templates import TEMPLATES
from app.core.types import AgentPermissions
from app.db.models import Approval, CustomerConfig
from tests import test_change_decisions
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_change_decisions import _decide, _run, _staff, _statuses

HUBSPOT = TEMPLATES[0]
ROOT = "/crm/v3/objects/contacts"
BEFORE = {"firstname": "Noa", "phone": "100", "city": None}
UPDATE = {"method": "PATCH", "path": f"{ROOT}/512", "body": {"properties": {"phone": "200", "city": "Haifa"}}}


class HubSpot:
    def __init__(self) -> None:
        self.properties = copy.deepcopy(BEFORE)
        self.calls: list[tuple] = []

    def _record(self, names):
        return {"id": "512", "properties": {name: self.properties.get(name) for name in names}}

    async def request(self, method, path, params=None, body=None):
        self.calls.append((method, path, copy.deepcopy(body)))
        url = urlparse(path)
        if method == "POST" and url.path == f"{ROOT}/search":
            return {"results": [self._record(["firstname"])]}
        if url.path != f"{ROOT}/512":
            return {"error": "Not found"}
        if method == "PATCH":
            self.properties.update(body["properties"])
            return self._record(self.properties)
        # As HubSpot does: only the default properties unless others are asked for.
        asked = parse_qs(url.query).get("properties", [""])[0].split(",")
        return self._record(["firstname", *[name for name in asked if name]])


@pytest.fixture
def hubspot(monkeypatch) -> HubSpot:
    fake = HubSpot()
    for module in ("app.core.changes", "app.tools.company_api"):
        monkeypatch.setattr(f"{module}.get_company_api", lambda settings: fake)
    original = test_change_decisions._api_agent
    monkeypatch.setattr(
        test_change_decisions, "_api_agent",
        lambda: replace(original(), permissions=AgentPermissions(company_api_paths=["/crm"])),
    )
    return fake


async def _applied(client, application, key: str = "hubspot") -> dict:
    """Save the template through the settings endpoint, as the setup page does."""
    headers = await _staff(application)
    listed = (await client.get("/staff/company-api/templates", headers=headers)).json()
    template = next(item for item in listed if item["key"] == key)
    saved = await client.put("/staff/settings", headers=headers, json={
        "company_api_mode": "live", "company_api_base_url": template["base_url"], "company_api_auth": template["auth"],
        "company_api_token": "pat-secret", "company_api_guide": template["guide"],
        "company_api_paths": template["allowed_paths"], "company_api_write_paths": template["write_paths"],
        "write_policy": template["write_policy"],
    })
    assert saved.status_code == 200, saved.text
    return headers


@pytest.mark.asyncio
async def test_a_template_applies_to_the_settings(api):
    client, application = api
    headers = await _applied(client, application)
    stored = (await client.get("/staff/settings", headers=headers)).json()
    assert stored["company_api_base_url"] == "https://api.hubapi.com"
    assert stored["company_api_paths"] == HUBSPOT["allowed_paths"]
    assert stored["company_api_write_paths"] == HUBSPOT["write_paths"]
    assert stored["company_api_guide"] == HUBSPOT["guide"]
    assert stored["write_policy"]["default"] == "auto" and stored["write_policy"]["rules"][0]["decision"] == "approve"
    async with application.state.session_factory() as session:
        assert (await session.get(CustomerConfig, "acme_test")).company_api_auth == "bearer"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [UPDATE["body"], UPDATE["body"]["properties"]])
async def test_update_then_reject_restores_through_body_root(api, hubspot, body):
    client, application = api
    headers = await _applied(client, application)
    search = {"method": "POST", "path": f"{ROOT}/search", "body": {"query": "Noa"}}
    message = await _run(client, application, headers, search, {**UPDATE, "body": body})
    assert [call[0] for call in hubspot.calls] == ["POST", "GET", "PATCH"]  # the search ran as a read
    assert hubspot.calls[-1][2] == UPDATE["body"]
    assert await _statuses(application) == ["applied"]
    summary = message["content"]["text"]
    assert "contact 512" in summary and "phone 100 → 200" in summary and "city" in summary and "properties" not in summary
    done = await _decide(client, headers, message, "reject")
    assert [item["outcome"] for item in done.json()["content"]["items"]] == ["reverted"], done.text
    assert hubspot.calls[-1][2] == {"properties": {"phone": "100", "city": ""}}
    assert hubspot.properties == {**BEFORE, "city": ""}


PIPEDRIVE = next(item for item in TEMPLATES if item["key"] == "pipedrive")
PERSON = "/api/v2/persons/512"


class Pipedrive:
    def __init__(self) -> None:
        self.records = {PERSON: {"id": 512, "name": "Noa", "org_id": 3}, "/api/v2/deals/5": {"id": 5, "title": "Roof", "value": 100}}
        self.calls: list[tuple] = []

    async def request(self, method, path, params=None, body=None):
        self.calls.append((method, path, copy.deepcopy(body)))
        if method == "POST":
            new = f"{path}/900"
            self.records[new] = {"id": 900, **body}
            return {"success": True, "data": self.records[new]}
        if path not in self.records:
            return {"success": True, "data": []}
        if method == "PATCH":
            self.records[path].update(body)
        if method == "DELETE":
            return {"success": True, "data": self.records.pop(path)}
        return {"success": True, "data": dict(self.records[path])}


@pytest.fixture
def pipedrive(monkeypatch) -> Pipedrive:
    fake = Pipedrive()
    for module in ("app.core.changes", "app.tools.company_api"):
        monkeypatch.setattr(f"{module}.get_company_api", lambda settings: fake)
    original = test_change_decisions._api_agent
    monkeypatch.setattr(
        test_change_decisions, "_api_agent",
        lambda: replace(original(), permissions=AgentPermissions(company_api_paths=PIPEDRIVE["allowed_paths"])),
    )
    return fake


def _call(method: str, path: str, body: dict | None = None) -> dict:
    return {"method": method, "path": path, **({"body": body} if body is not None else {})}


async def _turns(client, application, headers, *calls: dict) -> None:
    """One chat turn per call, for turns that may change nothing and so post no changes card."""
    application.state.agents["office-assistant"] = test_change_decisions._api_agent()
    for call in calls:
        application.state.gemini = FakeGemini([call_response("company_api_request", call, "c1"), text_response("Done.")])
        created = await client.post("/staff/conversations", headers=headers, json={"agent_name": "office-assistant"})
        sent = await client.post(
            f"/staff/conversations/{created.json()['id']}/messages",
            headers=headers, json={"agent_name": "office-assistant", "message": "Do it"},
        )
        assert sent.status_code == 200, sent.text


@pytest.mark.asyncio
async def test_pipedrive_applies_with_its_token_header(api):
    client, application = api
    headers = await _applied(client, application, "pipedrive")
    stored = (await client.get("/staff/settings", headers=headers)).json()
    assert stored["company_api_base_url"] == "https://api.pipedrive.com"
    assert stored["company_api_auth"] == "header:x-api-token"
    assert stored["company_api_paths"] == PIPEDRIVE["allowed_paths"]
    assert stored["company_api_write_paths"] == PIPEDRIVE["write_paths"]


@pytest.mark.asyncio
async def test_pipedrive_reads_stay_inside_the_allowed_paths(api, pipedrive):
    client, application = api
    headers = await _applied(client, application, "pipedrive")
    allowed = [
        "/api/v2/persons", PERSON, "/api/v2/persons/search", "/api/v2/organizations/search",
        "/api/v2/deals/5", "/api/v2/activities", "/api/v1/notes/7",
    ]
    outside = ["/api/v2/products", "/api/v1/users", "/api/v2/personsX", "/v1/notes"]
    await _turns(client, application, headers, *[_call("GET", path) for path in [*allowed, *outside]])
    assert [call[1] for call in pipedrive.calls] == allowed


@pytest.mark.asyncio
async def test_pipedrive_mapped_writes_run_and_reject_undoes_them(api, pipedrive):
    client, application = api
    headers = await _applied(client, application, "pipedrive")
    before = copy.deepcopy(pipedrive.records)
    turns = [
        [
            _call("PATCH", PERSON, {"name": "Noa Levi"}),
            _call("PATCH", "/api/v2/deals/5", {"value": 250}),
            _call("POST", "/api/v2/persons", {"name": "Dan"}),
        ],
        [
            _call("POST", "/api/v2/deals", {"title": "Fence"}),
            _call("POST", "/api/v1/notes", {"content": "Called", "deal_id": 5}),
            _call("POST", "/api/v2/activities", {"subject": "Call", "type": "call"}),
        ],
    ]
    messages = [await _run(client, application, headers, *calls) for calls in turns]
    assert "name Noa → Noa Levi" in messages[0]["content"]["text"] and "value 100 → 250" in messages[0]["content"]["text"]
    for message in messages:
        assert [item["reversible"] for item in message["content"]["items"]] == [True] * 3
        done = await _decide(client, headers, message, "reject")
        assert [item["outcome"] for item in done.json()["content"]["items"]] == ["reverted"] * 3, done.text
    assert pipedrive.records == before


@pytest.mark.asyncio
async def test_pipedrive_deletes_and_unmapped_writes_wait_for_approval(api, pipedrive):
    client, application = api
    headers = await _applied(client, application, "pipedrive")
    await _turns(
        client, application, headers,
        _call("DELETE", PERSON), _call("PATCH", "/api/v2/organizations/3", {"name": "Other"}),
    )
    assert [call for call in pipedrive.calls if call[0] != "GET"] == []
    async with application.state.session_factory() as session:
        waiting = list(await session.scalars(select(Approval)))
        assert sorted(row.payload["args"]["method"] for row in waiting) == ["DELETE", "PATCH"]
        assert {row.status for row in waiting} == {"pending"}
