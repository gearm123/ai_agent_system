"""Company write rules: when a write runs, waits for approval, or is refused."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.approvals import execute_approval
from app.core.registry import Registry
from app.core.runner import run_agent
from app.core.types import AgentPermissions
from app.core.write_policy import decide_write, record_count
from app.db.models import Approval, ChangeRecord, CustomerConfig, Message, User, utcnow
from app.db.repositories import save_customer, sync_agents
from app.staff.login import ensure_embed_secret
from app.tools.company_api import register as register_company_api
from tests.conftest import make_settings
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_runner import agent_with


WRITE_PATHS = [
    {"method": "POST", "path": "/orders", "delete": "/orders/{id}"},
    {"method": "PATCH", "path": "/orders/{id}", "read": "/orders/{id}"},
    {"method": "PATCH", "path": "/leads/{id}", "read": "/leads/{id}"},
    {"method": "POST", "path": "/leads", "delete": "/leads/{id}"},
]


def company(**policy) -> SimpleNamespace:
    return SimpleNamespace(write_policy=policy, company_api_write_paths=WRITE_PATHS)


def api(method: str = "POST", path: str = "/orders", **extra) -> dict:
    return {"method": method, "path": path, **extra}


AUTO = company(default="auto")


def test_the_default_is_approval():
    assert decide_write(company(), "company_api_request", api(), "staff") == "approve"
    assert decide_write(company(default="nonsense"), "company_api_request", api(), "staff") == "approve"
    assert decide_write(AUTO, "company_api_request", api(), "staff") == "auto"


def test_a_visitor_write_always_waits_for_approval():
    for decision in ("auto", "block"):
        policy = company(default="auto", rules=[{"match": {"tool": "company_api_request"}, "decision": decision}])
        assert decide_write(policy, "company_api_request", api(), "visitor") == "approve"


def test_a_write_that_cannot_be_undone_waits():
    broad = company(default="auto", approve_deletes=False)
    assert decide_write(broad, "email_send", {"to": "a@x.test"}, "staff") == "approve"
    assert decide_write(broad, "drive_move_file", {"file_id": "f"}, "staff") == "approve"
    assert decide_write(broad, "company_api_request", api("PUT", "/unmapped/1"), "staff") == "approve"
    assert decide_write(broad, "company_api_request", api("DELETE", "/orders/7"), "staff") == "approve"


def test_a_rule_that_names_an_irreversible_write_opts_in():
    rules = [
        {"match": {"tool": "email_send"}, "decision": "auto"},
        {"match": {"tool": "company_api_request", "method": "DELETE", "path": "/orders/*"}, "decision": "auto"},
    ]
    opted = company(rules=rules)
    assert decide_write(opted, "email_send", {"to": "a@x.test"}, "staff") == "auto"
    assert decide_write(opted, "company_api_request", api("DELETE", "/orders/7"), "staff") == "auto"
    assert decide_write(opted, "company_api_request", api("DELETE", "/leads/7"), "staff") == "approve"
    assert decide_write(opted, "drive_move_file", {"file_id": "f"}, "staff") == "approve"
    assert decide_write(opted, "email_send", {"to": "a@x.test"}, "visitor") == "approve"
    assert decide_write(opted, "email_send", {"to": "a@x.test"}, "automation") == "approve"


def test_the_first_matching_rule_decides():
    rules = [
        {"match": {"tool": "company_api_request", "method": "patch", "path": "/orders/*"}, "decision": "block"},
        {"match": {"tool": "company_api_request", "method": "POST"}, "decision": "auto"},
    ]
    policy = company(rules=rules)
    assert decide_write(policy, "company_api_request", api("PATCH", "orders/7/"), "staff") == "block"
    assert decide_write(policy, "company_api_request", api("PATCH", "/leads/7"), "staff") == "approve"
    assert decide_write(policy, "company_api_request", api(), "staff") == "auto"


def test_deletes_and_bulk_changes_wait():
    ruled = company(default="auto", rules=[{"match": {"tool": "company_api_request"}, "decision": "block"}])
    assert decide_write(ruled, "company_api_request", api("delete"), "staff") == "block"
    assert decide_write(AUTO, "company_api_request", api("delete"), "staff") == "approve"
    ten = api(body={"items": list(range(10))})
    eleven = api(body={"data": {"items": list(range(11))}})
    assert decide_write(AUTO, "company_api_request", ten, "staff") == "auto"
    assert decide_write(AUTO, "company_api_request", eleven, "staff") == "approve"
    assert decide_write(AUTO, "company_api_request", api(params={"ids": ",".join("abcdefghijk")}), "staff") == "approve"
    assert record_count("email_send", {"to": "a@x.test; b@x.test", "cc": "c@x.test"}) == 3


def test_doubt_automation_and_unclear_paths_wait():
    assert decide_write(AUTO, "company_api_request", api(needs_confirmation=True), "staff") == "approve"
    assert decide_write(AUTO, "company_api_request", api(), "automation") == "approve"
    assert decide_write(AUTO, "company_api_request", api(path="/a/../orders"), "staff") == "approve"
    blocked = company(rules=[{"match": {"tool": "email_send"}, "decision": "block"}])
    assert decide_write(blocked, "email_send", {"needs_confirmation": True}, "staff") == "block"


class FakeApi:
    """A company API with one lead."""

    def __init__(self) -> None:
        self.lead = {"id": 212, "status": "new"}
        self.writes: list[tuple[str, str]] = []

    async def request(self, method, path, params=None, body=None):
        if method == "GET":
            return {"lead": dict(self.lead)} if path == "/leads/212" else {"error": "Not found"}
        self.writes.append((method, path))
        if method == "POST":
            return {"id": 213, **(body or {})}
        self.lead.update(body or {})
        return {"lead": dict(self.lead)}


@pytest.fixture
def backend(monkeypatch) -> FakeApi:
    fake = FakeApi()
    for module in ("app.core.changes", "app.tools.company_api"):
        monkeypatch.setattr(f"{module}.get_company_api", lambda settings: fake)
    return fake


def _api_registry() -> Registry:
    registry = Registry()
    register_company_api(registry)
    return registry


def _api_agent():
    return replace(agent_with("company_api_request"), permissions=AgentPermissions(company_api_paths=["/leads"]))


async def _company(session, **policy) -> CustomerConfig:
    config = CustomerConfig(customer_id="plant", write_policy=policy, company_api_write_paths=WRITE_PATHS)
    session.add(config)
    session.add(User(id="dana", customer_id="plant", name="Dana", role="staff", allowed_agents=[]))
    await session.commit()
    return config


async def _write(session, args: dict, *, user_id: str | None = "dana"):
    result = await run_agent(
        session=session,
        agent=_api_agent(),
        settings=make_settings(),
        registry=_api_registry(),
        gemini=FakeGemini([call_response("company_api_request", args, "w1"), text_response("Done.")]),
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id=user_id,
        message="Change it",
        task=None,
        context=None,
        trigger="chat",
    )
    approvals = list((await session.execute(select(Approval).where(Approval.run_id == result.run_id))).scalars())
    messages = list((await session.execute(
        select(Message).where(Message.run_id == result.run_id).order_by(Message.seq)
    )).scalars())
    changes = list((await session.execute(select(ChangeRecord).where(ChangeRecord.run_id == result.run_id))).scalars())
    response = next(row.content["result"] for row in messages if row.type == "function_response")
    return SimpleNamespace(result=result, approvals=approvals, messages=messages, changes=changes, response=response)


UPDATE = {"method": "PATCH", "path": "/leads/212", "body": {"status": "contacted"}}


@pytest.mark.asyncio
@pytest.mark.parents("plant")
async def test_an_update_stores_the_snapshot_and_posts_a_summary(session, backend):
    await _company(session, default="auto")
    done = await _write(session, UPDATE)
    assert backend.writes == [("PATCH", "/leads/212")] and done.approvals == []
    [change] = done.changes
    assert change.before == {"lead": {"id": 212, "status": "new"}}
    assert change.after == {"lead": {"id": 212, "status": "contacted"}}
    assert change.reversible and change.status == "applied"
    summary = done.messages[-1]
    assert summary.type == "changes"
    assert summary.content["text"] == "lead 212: status new → contacted"
    assert summary.content["change_record_ids"] == [change.id]
    assert [row.content["text"] for row in done.messages if row.role == "model" and row.type == "text"] == ["Done."]


@pytest.mark.asyncio
@pytest.mark.parents("plant")
async def test_a_create_is_recorded_with_its_delete_path(session, backend):
    await _company(session, default="auto")
    done = await _write(session, {"method": "POST", "path": "/leads", "body": {"name": "Noa"}})
    [change] = done.changes
    assert (change.revert_method, change.revert_path, change.reversible) == ("DELETE", "/leads/213", True)
    assert change.before is None
    assert done.messages[-1].content["text"] == "lead 213: created"


@pytest.mark.asyncio
@pytest.mark.parents("plant")
async def test_unmapped_or_unreadable_writes_wait(session, backend):
    await _company(session, default="auto")
    for path in ("/leads/212/notes", "/leads/999"):  # no mapping; a record that cannot be read
        done = await _write(session, {"method": "PATCH", "path": path, "body": {"status": "x"}})
        assert done.response["status"] == "pending_approval" and len(done.approvals) == 1
        assert done.changes == [] and not [row for row in done.messages if row.type == "changes"]
    assert backend.writes == []


@pytest.mark.asyncio
@pytest.mark.parents("plant")
async def test_an_approved_write_is_logged_when_it_runs(session, backend):
    await _company(session)
    done = await _write(session, UPDATE)
    assert backend.writes == []
    await execute_approval(
        session, done.approvals[0], decided_by="dana", registry=_api_registry(),
        settings=make_settings(), gemini=None, agents={"office-assistant": _api_agent()},
    )
    change = (await session.execute(select(ChangeRecord))).scalars().one()
    assert change.before["lead"]["status"] == "new" and change.reversible
    posted = (await session.execute(select(Message).where(Message.type == "changes"))).scalars().one()
    assert posted.content["change_record_ids"] == [change.id]


@pytest.mark.asyncio
@pytest.mark.parents("plant")
async def test_the_runner_queues_or_refuses_a_write(session, backend):
    config = await _company(session, default="auto")
    doubtful = await _write(session, {**UPDATE, "needs_confirmation": True, "reason": "two leads match"})
    assert doubtful.response["status"] == "pending_approval"
    assert "needs_confirmation" not in doubtful.approvals[0].payload["args"]
    assert "two leads match" in doubtful.approvals[0].summary

    config.write_policy = {"rules": [{"match": {"tool": "company_api_request"}, "decision": "block"}]}
    await session.commit()
    refused = await _write(session, UPDATE)
    assert refused.approvals == [] and "not allowed" in refused.response["error"]

    visitor = await _write(session, UPDATE, user_id=None)  # blocked for staff, yet a visitor still queues
    assert visitor.response["status"] == "pending_approval" and backend.writes == []


def _embed_token(secret: str, email: str) -> str:
    claims = {"company_id": "acme_test", "email": email, "exp": int(utcnow().timestamp()) + 300}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    digest = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    return body + "." + base64.urlsafe_b64encode(digest).decode().rstrip("=")


@pytest.mark.asyncio
async def test_the_embedded_staff_chat_can_write_without_approval(api, backend):
    client, application = api
    async with application.state.session_factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=["office-assistant"], sources=[])
        session.add(User(
            id="eve", customer_id="acme_test", name="Eve", role="admin",
            email="eve@example.com", active=True, allowed_agents=[],
        ))
        session.add(CustomerConfig(
            customer_id="acme_test", write_policy={"default": "auto"},
            company_api_write_paths=WRITE_PATHS, company_api_paths=["/leads"],
        ))
        await session.commit()
        secret = await ensure_embed_secret(session, application.state.settings, "acme_test")
    signed_in = await client.post("/auth/embed", json={"token": _embed_token(secret, "eve@example.com")})
    assert signed_in.status_code == 200
    client.cookies.clear()  # a third-party iframe has only the header
    headers = {"X-Staff-Session": signed_in.json()["session_token"]}
    application.state.agents["office-assistant"] = replace(
        application.state.agents["office-assistant"], tools=["company_api_request"],
        permissions=AgentPermissions(company_api_paths=["/leads"]),
    )
    application.state.gemini = FakeGemini([call_response("company_api_request", UPDATE, "w1"), text_response("Done.")])
    sent = await client.post(
        "/staff/conversations", headers=headers, json={"agent_name": "office-assistant"}
    )
    conversation_id = sent.json()["id"]
    replied = await client.post(
        f"/staff/conversations/{conversation_id}/messages",
        headers=headers,
        json={"agent_name": "office-assistant", "message": "Mark lead 212 contacted"},
    )
    assert replied.status_code == 200
    assert backend.writes == [("PATCH", "/leads/212")]
    async with application.state.session_factory() as session:
        assert (await session.execute(select(Approval))).scalars().all() == []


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
