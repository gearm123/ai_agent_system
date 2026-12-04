"""Write-path mappings for an API whose read shape differs from its write shape."""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest
from sqlalchemy import select

from app.core.types import AgentPermissions
from app.core.write_paths import match_write
from app.db.models import Approval, CustomerConfig, Message
from tests import test_change_decisions
from tests.test_change_decisions import _decide, _run, _staff, _statuses

PATH = "/api/admin/photographers/5"
MAPPING = {
    "method": "PATCH",
    "path": "/api/admin/photographers/{id}",
    "read": "/api/admin/photographers/{id}",
    "read_root": "photographer",
    "static_body": {"action": "edit"},
    "field_map": {"hourlyRate": {"field": "hourlyRateCents", "scale": 100}, "portfolios": {"field": "portfolioUrls"}},
}
BEFORE = {"id": 5, "name": "Tempo", "hourlyRateCents": 1999, "portfolioUrls": ["https://a.test"]}
# No "action" from the model: the mapping adds it.
UPDATE = {"method": "PATCH", "path": PATH, "body": {"hourlyRate": 150, "portfolios": ["https://b.test"]}}


class PhotographerApi:
    def __init__(self) -> None:
        self.record = copy.deepcopy(BEFORE)
        self.bodies: list[dict] = []
        self.as_text = False

    async def request(self, method, path, params=None, body=None):
        if path != PATH:
            return {"error": "Not found"}
        if method == "PATCH":
            if (body or {}).get("action") != "edit":
                return {"error": "Unknown action"}
            self.bodies.append(body)
            if "hourlyRate" in body:
                cents = round(float(body["hourlyRate"]) * 100)
                self.record["hourlyRateCents"] = str(cents) if self.as_text else cents
            if "portfolios" in body:
                self.record["portfolioUrls"] = body["portfolios"]
        return {"photographer": copy.deepcopy(self.record)}


@pytest.fixture
def photographers(monkeypatch) -> PhotographerApi:
    fake = PhotographerApi()
    for module in ("app.core.changes", "app.tools.company_api"):
        monkeypatch.setattr(f"{module}.get_company_api", lambda settings: fake)
    return fake


async def _mapped(application) -> dict:
    headers = await _staff(application)
    async with application.state.session_factory() as session:
        config = await session.get(CustomerConfig, "acme_test")
        config.company_api_write_paths = [MAPPING]
        config.company_api_paths = ["/api/admin"]
        await session.commit()
    return headers


@pytest.fixture(autouse=True)
def allowed_paths(monkeypatch):
    original = test_change_decisions._api_agent
    monkeypatch.setattr(
        test_change_decisions, "_api_agent",
        lambda: replace(original(), permissions=AgentPermissions(company_api_paths=["/api/admin"])),
    )


@pytest.mark.asyncio
async def test_update_then_reject_restores_the_values(api, photographers):
    client, application = api
    headers = await _mapped(application)
    message = await _run(client, application, headers, UPDATE)
    assert photographers.bodies == [{**UPDATE["body"], "action": "edit"}]
    summary = message["content"]["text"]
    assert "hourlyRate 19.99 → 150" in summary and "portfolios" in summary and "action" not in summary
    done = await _decide(client, headers, message, "reject")
    assert [item["outcome"] for item in done.json()["content"]["items"]] == ["reverted"]
    assert photographers.record == BEFORE
    assert photographers.bodies[-1] == {"action": "edit", "hourlyRate": 19.99, "portfolios": ["https://a.test"]}
    async with application.state.session_factory() as session:
        last = (await session.execute(select(Message).order_by(Message.seq.desc()).limit(1))).scalar_one()
    assert "hourlyRate reverted to 19.99" in last.content["text"] and "action" not in last.content["text"]


@pytest.mark.asyncio
async def test_a_later_change_is_a_conflict(api, photographers):
    client, application = api
    headers = await _mapped(application)
    message = await _run(client, application, headers, UPDATE)
    photographers.record["hourlyRateCents"] = 20000
    done = await _decide(client, headers, message, "reject")
    [item] = done.json()["content"]["items"]
    assert item["outcome"] == "conflict" and "hourlyRate" in item["note"]
    assert photographers.record["hourlyRateCents"] == 20000 and len(photographers.bodies) == 1
    assert await _statuses(application) == ["revert_conflict"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cents, rate", [("28900", 289), ("289.00", 2.89), ("1999", 19.99)])
async def test_string_cents_revert_in_the_write_unit(api, photographers, cents, rate):
    client, application = api
    headers = await _mapped(application)
    photographers.record["hourlyRateCents"] = cents
    photographers.as_text = True
    message = await _run(client, application, headers, {**UPDATE, "body": {"hourlyRate": "150"}})
    assert f"hourlyRate {rate} → 150" in message["content"]["text"]
    done = await _decide(client, headers, message, "reject")
    assert [item["outcome"] for item in done.json()["content"]["items"]] == ["reverted"], done.text
    assert photographers.bodies[-1] == {"action": "edit", "hourlyRate": rate}


@pytest.mark.asyncio
@pytest.mark.parametrize("cents", ["", "n/a", "1_000", "nan", None])
async def test_a_non_numeric_value_is_not_revertible(api, photographers, cents):
    client, application = api
    headers = await _mapped(application)
    photographers.record["hourlyRateCents"] = cents
    with pytest.raises(RuntimeError):  # no changes message: the write waits for a person instead of running
        await _run(client, application, headers, UPDATE)
    assert photographers.bodies == [] and await _statuses(application) == []
    async with application.state.session_factory() as session:
        [waiting] = (await session.execute(select(Approval))).scalars().all()
    assert waiting.status == "pending"


@pytest.mark.asyncio
async def test_a_value_that_stops_being_numeric_is_not_reverted(api, photographers):
    client, application = api
    headers = await _mapped(application)
    message = await _run(client, application, headers, UPDATE)
    photographers.record["hourlyRateCents"] = "n/a"
    done = await _decide(client, headers, message, "reject")
    [item] = done.json()["content"]["items"]
    assert item["outcome"] == "cant_undo" and "hourlyRate" in item["note"], done.text
    assert len(photographers.bodies) == 1


def test_another_value_for_a_static_field_is_not_this_mapping():
    config = CustomerConfig(customer_id="x", company_api_write_paths=[MAPPING])
    args = {"method": "PATCH", "path": PATH, "body": {"action": "approve"}}
    assert match_write(config, "company_api_request", args) is None
