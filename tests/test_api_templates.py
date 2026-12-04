"""Connector templates, and a HubSpot-shaped API with its fields wrapped under "properties"."""

from __future__ import annotations

import copy
from dataclasses import replace
from urllib.parse import parse_qs, urlparse

import pytest

from app.connectors.templates import TEMPLATES
from app.core.types import AgentPermissions
from app.db.models import CustomerConfig
from tests import test_change_decisions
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


async def _applied(client, application) -> dict:
    """Save the template through the settings endpoint, as the setup page does."""
    headers = await _staff(application)
    listed = (await client.get("/staff/company-api/templates", headers=headers)).json()
    template = next(item for item in listed if item["key"] == "hubspot")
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
