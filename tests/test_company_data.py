"""Exporting and deleting a company, and keeping companies apart."""

from __future__ import annotations

import io
import zipfile

import pytest
from sqlalchemy import func, select

from app.db.models import (
    AgentRun, Approval, ApprovalPolicy, Base, ChangeRecord, Contact, ContactSession, Conversation, Customer,
    CustomerConfig, CustomerConnection, Message, Schedule, UploadedItem, User, Widget, utcnow,
)
from app.db.repositories import save_customer, sync_agents
from app.staff.sessions import open_staff_session
from app.widgets import open_session

AGENT = "office-assistant"
SECRETS = ("SEALED-SECRETS", "SEALED-EMBED", "SEALED-IDENTITY", "SEALED-REFRESH", "BODY-PASSWORD")


async def _company(application, cid: str) -> dict:
    """A company with one admin and one of each thing. Returns its ids and its admin's headers."""
    async with application.state.session_factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id=cid, name=cid, agents=[AGENT], sources=[])
        session.add(User(id=f"{cid}-admin", customer_id=cid, name="Admin", role="admin", allowed_agents=[]))
        session.add(CustomerConfig(customer_id=cid, secrets_enc="", embed_secret_enc="SEALED-EMBED"))
        session.add(CustomerConnection(customer_id=cid, platform="google", refresh_token="SEALED-REFRESH"))
        widget = Widget(id=f"{cid}-widget", company_id=cid, public_key=f"{cid}-key", agent_name=AGENT, identity_secret_enc="SEALED-IDENTITY")
        contact = Contact(id=f"{cid}-contact", company_id=cid, name="Visitor")
        session.add_all([widget, contact])
        await session.flush()
        token = await open_session(session, contact, widget)
        browser = (await session.execute(select(ContactSession).where(ContactSession.contact_id == contact.id))).scalar_one()
        chat = Conversation(id=f"{cid}-chat", customer_id=cid, agent_name=AGENT, user_id=f"{cid}-admin", title=f"{cid} private title")
        visit = Conversation(id=f"{cid}-visit", customer_id=cid, agent_name=AGENT, contact_id=contact.id, contact_session_id=browser.id)
        session.add_all([chat, visit])
        await session.flush()
        run = AgentRun(id=f"{cid}-run", customer_id=cid, agent_name=AGENT, conversation_id=chat.id, trigger="chat", status="completed")
        session.add(run)
        await session.flush()
        session.add(Message(id=f"{cid}-message", conversation_id=chat.id, run_id=run.id, seq=1, role="model", type="changes", content={"text": f"{cid} private text"}))
        session.add(Approval(id=f"{cid}-approval", customer_id=cid, agent_name=AGENT, conversation_id=chat.id, run_id=run.id, action="email_send", payload={}, summary="x", status="pending"))
        session.add(ChangeRecord(company_id=cid, run_id=run.id, conversation_id=chat.id, tool="company_api_request", path="/x", request_body={"password": "BODY-PASSWORD", "name": "kept"}))
        session.add(UploadedItem(customer_id=cid, name="file.txt", text=f"{cid} file text"))
        session.add(ApprovalPolicy(id=f"{cid}-policy", customer_id=cid, action="*", approver_role="admin"))
        session.add(Schedule(id=f"{cid}-schedule", customer_id=cid, agent_name=AGENT, cron="0 8 * * *", timezone="UTC", next_run_at=utcnow()))
        await session.commit()
        staff = await open_staff_session(session, user_id=f"{cid}-admin", customer_id=cid, platform_admin=False)
    return {"headers": {"X-Staff-Session": staff}, "visitor": {"X-Widget-Key": f"{cid}-key", "X-Session-Token": token}}


async def _platform(application, cid: str) -> dict:
    async with application.state.session_factory() as session:
        session.add(User(id="root", customer_id=None, name="Root", role="platform_admin", allowed_agents=[]))
        await session.commit()
        token = await open_staff_session(session, user_id="root", customer_id=cid, platform_admin=True)
    return {"X-Staff-Session": token}


async def _left(application, cid: str) -> dict[str, int]:
    found = {}
    async with application.state.session_factory() as session:
        for table in Base.metadata.sorted_tables:
            for name in ("customer_id", "company_id", "id", "conversation_id", "widget_id", "contact_id"):
                if name not in table.c or (name == "id" and table.name != "customers"):
                    continue
                column = table.c[name]
                where = column == cid if name in ("customer_id", "company_id", "id") else column.like(f"{cid}-%")
                count = (await session.execute(select(func.count()).select_from(table).where(where))).scalar_one()
                if count:
                    found[f"{table.name}.{name}"] = count
    return found


def _files(content: bytes) -> dict[str, str]:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return {name: archive.read(name).decode() for name in archive.namelist()}


@pytest.mark.asyncio
async def test_export_has_the_company_data_and_no_secrets(api):
    client, application = api
    ours = await _company(application, "alpha")
    await _company(application, "beta")
    done = await client.get("/staff/company-export", headers=ours["headers"])
    assert done.status_code == 200 and done.headers["content-type"] == "application/zip"
    files = _files(done.content)
    assert set(files) == {f"{name}.json" for name in ("conversations", "messages", "agent_runs", "change_records", "knowledge_items", "settings")}
    text = "".join(files.values())
    assert "alpha private text" in text and "alpha file text" in text and "kept" in files["change_records.json"]
    assert "beta" not in text
    assert not any(secret in text for secret in SECRETS)
    assert (await client.get("/staff/company-export?company_id=beta", headers=ours["headers"])).status_code == 404
    platform = await _platform(application, "alpha")
    other = await client.get("/staff/company-export?company_id=beta", headers=platform)
    assert "beta private text" in _files(other.content)["messages.json"]


@pytest.mark.asyncio
async def test_only_a_platform_admin_deletes_and_only_with_the_id(api):
    client, application = api
    ours = await _company(application, "alpha")
    await _company(application, "beta")
    kept = await _left(application, "beta")

    async def remove(headers, cid, confirm):
        return await client.request("DELETE", f"/staff/companies/{cid}", headers=headers, json={"confirm": confirm})

    assert (await remove(ours["headers"], "alpha", "alpha")).status_code == 403
    assert (await remove(ours["headers"], "beta", "beta")).status_code == 403
    platform = await _platform(application, "alpha")
    assert (await remove(platform, "alpha", "beta")).status_code == 400
    assert await _left(application, "alpha")
    assert (await remove(platform, "alpha", "alpha")).status_code == 200
    assert await _left(application, "alpha") == {}
    assert await _left(application, "beta") == kept
    assert (await client.get("/me", headers=platform)).status_code == 200
    assert (await remove(platform, "alpha", "alpha")).status_code == 404
    async with application.state.session_factory() as session:
        assert await session.get(Customer, "beta") is not None


@pytest.mark.asyncio
async def test_a_company_cannot_reach_another_companys_records(api):
    client, application = api
    ours = await _company(application, "alpha")
    await _company(application, "beta")
    before = await _left(application, "beta")
    chat, send = "/staff/conversations/beta-chat", {"agent_name": AGENT, "message": "hi"}
    talk = {"customer_id": "alpha", "user_id": "alpha-admin", "message": "hi", "conversation_id": "beta-chat"}
    attempts = [
        ("GET", f"{chat}/messages", None), ("POST", f"{chat}/messages", send), ("PATCH", chat, {"title": "x"}),
        ("DELETE", chat, None), ("POST", f"{chat}/stop", None),
        ("POST", "/staff/changes/beta-message/accept", None), ("POST", "/staff/changes/beta-message/reject", None),
        ("GET", "/staff/approvals/beta-approval", None), ("POST", "/staff/approvals/beta-approval/approve", {}),
        ("POST", "/staff/approvals/beta-approval/reject", {}), ("POST", "/staff/approvals/beta-approval/retry", None),
        ("GET", "/conversations/beta-chat", None), ("GET", "/conversations/beta-chat/messages", None),
        ("PATCH", "/conversations/beta-chat", {"title": "x"}), ("POST", "/conversations/beta-chat/claim", None),
        ("POST", "/conversations/beta-chat/reply", {"text": "x"}), ("GET", "/runs/beta-run", None),
        ("GET", "/approvals?customer_id=beta", None), ("GET", "/approvals/beta-approval", None),
        ("POST", "/approvals/beta-approval/approve", {"customer_id": "beta"}),
        ("POST", "/approvals/beta-approval/reject", {"customer_id": "alpha"}),
        ("GET", "/agents?customer_id=beta", None), ("GET", f"/agents/{AGENT}/conversations?customer_id=beta", None),
        ("POST", f"/agents/{AGENT}/chat", {**talk, "customer_id": "beta"}), ("POST", f"/agents/{AGENT}/chat", talk),
        ("GET", f"/agents/{AGENT}/notes?customer_id=beta", None),
        ("GET", "/customers/beta/schedules", None), ("GET", "/customers/beta/config", None),
        ("GET", "/widgets?company_id=beta", None), ("GET", "/widgets/beta-widget", None),
        ("PATCH", "/staff/widgets/beta-widget", {"greeting": "x"}), ("DELETE", "/staff/policies/beta-policy", None),
        ("DELETE", "/staff/schedules/beta-schedule", None), ("PATCH", "/staff/users/beta-admin", {"active": False}),
        ("POST", "/auth/switch", {"company_id": "beta"}),
    ]
    leaks = []
    for method, path, body in attempts:
        answer = await client.request(method, path, headers=ours["headers"], json=body)
        if answer.status_code not in {401, 403, 404}:
            leaks.append((method, path, answer.status_code))
    assert leaks == []
    for path in ("/staff/conversations", "/staff/approvals", "/staff/sources", "/staff/settings", "/staff/reports/runs"):
        answer = await client.get(path, headers=ours["headers"])
        assert answer.status_code == 200 and "beta" not in answer.text, path
    review = await client.post("/staff/review", headers=ours["headers"], json={"conversation_ids": ["beta-chat"], "titles": ["beta private title"]})
    assert "beta private text" not in review.text
    for method, path, body in (("GET", "messages", None), ("GET", "progress", None), ("POST", "messages", {"text": "hi"})):
        answer = await client.request(method, f"/public/conversations/beta-visit/{path}", headers=ours["visitor"], json=body)
        assert answer.status_code == 404, path
    crossed = {**ours["visitor"], "X-Widget-Key": "beta-key"}
    assert (await client.get("/public/conversations", headers=crossed)).status_code == 401
    assert "beta" not in (await client.get("/public/conversations", headers=ours["visitor"])).text
    assert await _left(application, "beta") == before
