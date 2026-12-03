"""Company write rules: when a write runs, waits for approval, or is refused."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.registry import Registry, ToolSpec
from app.core.runner import run_agent
from app.core.write_policy import decide_write
from app.db.models import Approval, CustomerConfig, Message, User
from tests.conftest import make_settings
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_runner import agent_with


def company(**policy) -> SimpleNamespace:
    return SimpleNamespace(write_policy=policy)


def api(method: str = "POST", path: str = "/orders", **extra) -> dict:
    return {"method": method, "path": path, **extra}


AUTO = company(default="auto")


def test_the_default_is_approval():
    assert decide_write(company(), "company_api_request", api(), "staff") == "approve"
    assert decide_write(company(default="nonsense"), "company_api_request", api(), "staff") == "approve"
    assert decide_write(AUTO, "company_api_request", api(), "staff") == "auto"


def test_a_visitor_is_always_blocked():
    allow = company(default="auto", rules=[{"match": {"tool": "email_send"}, "decision": "auto"}])
    assert decide_write(allow, "email_send", {"to": "a@x.test"}, "visitor") == "block"


def test_the_first_matching_rule_decides():
    rules = [
        {"match": {"tool": "company_api_request", "method": "post", "path": "/orders/*"}, "decision": "block"},
        {"match": {"tool": "company_api_request", "method": "DELETE"}, "decision": "auto"},
        {"match": {"tool": "email_send"}, "decision": "auto"},
    ]
    policy = company(rules=rules)
    assert decide_write(policy, "company_api_request", api(path="orders/7/"), "staff") == "block"
    assert decide_write(policy, "company_api_request", api("PATCH", "/orders/7"), "staff") == "approve"
    assert decide_write(policy, "company_api_request", api("DELETE", "/orders/7"), "staff") == "auto"
    assert decide_write(policy, "email_send", {"to": "a@x.test"}, "staff") == "auto"


def test_deletes_and_bulk_changes_wait():
    assert decide_write(AUTO, "company_api_request", api("delete"), "staff") == "approve"
    relaxed = company(default="auto", approve_deletes=False)
    assert decide_write(relaxed, "company_api_request", api("DELETE"), "staff") == "auto"
    ten = api(body={"items": list(range(10))})
    eleven = api(body={"data": {"items": list(range(11))}})
    assert decide_write(AUTO, "company_api_request", ten, "staff") == "auto"
    assert decide_write(AUTO, "company_api_request", eleven, "staff") == "approve"
    assert decide_write(AUTO, "company_api_request", api(params={"ids": ",".join("abcdefghijk")}), "staff") == "approve"
    many = ",".join(f"u{n}@x.test" for n in range(11))
    assert decide_write(AUTO, "email_send", {"to": many}, "staff") == "approve"


def test_doubt_automation_and_unclear_paths_wait():
    assert decide_write(AUTO, "company_api_request", api(needs_confirmation=True), "staff") == "approve"
    assert decide_write(AUTO, "company_api_request", api(), "automation") == "approve"
    assert decide_write(AUTO, "company_api_request", api(path="/a/../orders"), "staff") == "approve"
    blocked = company(rules=[{"match": {"tool": "email_send"}, "decision": "block"}])
    assert decide_write(blocked, "email_send", {"needs_confirmation": True}, "staff") == "block"


def _registry(done: list[dict]) -> Registry:
    async def send(ctx, to: str):
        done.append({"to": to})
        return {"sent": True}

    registry = Registry()
    registry.register(ToolSpec(
        name="email_send",
        description="send",
        parameters={"type": "object", "properties": {"to": {"type": "string"}}, "required": ["to"]},
        implementation=send,
        side_effect=True,
    ))
    return registry


async def _send(session, *, user_id: str | None, args: dict) -> tuple[list[dict], list[Approval], dict]:
    done: list[dict] = []
    result = await run_agent(
        session=session,
        agent=agent_with("email_send"),
        settings=make_settings(),
        registry=_registry(done),
        gemini=FakeGemini([call_response("email_send", args, "w1"), text_response("Done.")]),
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id=user_id,
        message="Send it",
        task=None,
        context=None,
        trigger="chat",
    )
    approvals = list((await session.execute(select(Approval).where(Approval.run_id == result.run_id))).scalars())
    rows = (await session.execute(select(Message).where(Message.run_id == result.run_id, Message.type == "function_response"))).scalars()
    responses = [row.content["result"] for row in rows]
    return done, approvals, responses[0] if responses else {}


@pytest.mark.asyncio
@pytest.mark.parents("plant")
async def test_the_runner_runs_queues_or_refuses_a_write(session):
    config = CustomerConfig(customer_id="plant", write_policy={"default": "auto"})
    session.add(config)
    session.add(User(id="dana", customer_id="plant", name="Dana", role="staff", allowed_agents=[]))
    await session.commit()

    done, approvals, response = await _send(session, user_id="dana", args={"to": "a@x.test"})
    assert done == [{"to": "a@x.test"}] and approvals == [] and response == {"sent": True}

    done, approvals, response = await _send(
        session, user_id="dana", args={"to": "a@x.test", "needs_confirmation": True, "reason": "two people match"}
    )
    assert done == [] and response["status"] == "pending_approval"
    assert approvals[0].payload["args"] == {"to": "a@x.test"}
    assert "two people match" in approvals[0].summary

    config.write_policy = {"default": "approve"}
    await session.commit()
    done, approvals, response = await _send(session, user_id="dana", args={"to": "a@x.test"})
    assert done == [] and len(approvals) == 1

    config.write_policy = {"rules": [{"match": {"tool": "email_send"}, "decision": "block"}]}
    await session.commit()
    done, approvals, response = await _send(session, user_id="dana", args={"to": "a@x.test"})
    assert done == [] and approvals == [] and "not allowed" in response["error"]


@pytest.mark.asyncio
@pytest.mark.parents("plant")
async def test_a_visitor_write_never_runs_or_queues(session):
    session.add(CustomerConfig(customer_id="plant", write_policy={"default": "auto"}))
    await session.commit()
    done, approvals, response = await _send(session, user_id=None, args={"to": "a@x.test"})
    assert done == [] and approvals == [] and "error" in response


@pytest.mark.asyncio
async def test_only_an_admin_reads_and_changes_the_policy(api):
    client, _application = api
    root = {"X-API-Key": "test-key"}
    saved = await client.put("/customers/plant", headers=root, json={"name": "plant", "agents": ["office-assistant"]})
    assert saved.status_code == 200
    keys = {}
    for user_id, role in (("ada", "admin"), ("sam", "staff")):
        await client.put(f"/customers/plant/users/{user_id}", headers=root, json={"name": user_id, "role": role})
        created = await client.post("/customers/plant/keys", headers=root, json={"user_id": user_id})
        keys[user_id] = {"X-API-Key": created.json()["key"]}

    before = await client.get("/staff/settings", headers=keys["ada"])
    assert before.status_code == 200
    assert before.json()["write_policy"] == {"default": "approve", "rules": [], "approve_deletes": True, "approve_bulk_over": 10}
    change = {"write_policy": {"default": "auto", "approve_bulk_over": 3}}
    assert (await client.put("/staff/settings", headers=keys["sam"], json=change)).status_code == 403
    after = await client.put("/staff/settings", headers=keys["ada"], json=change)
    assert after.json()["write_policy"]["default"] == "auto"
    assert after.json()["write_policy"]["approve_bulk_over"] == 3
    bad = {"write_policy": {"default": "always"}}
    assert (await client.put("/staff/settings", headers=keys["ada"], json=bad)).status_code == 422
