"""A company's MCP server, against a real MCP server running in this process."""

from __future__ import annotations

import io
import zipfile

import httpx2
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from sqlalchemy import select

from app.connectors import mcp_client
from app.core.approvals import execute_approval
from app.core.registry import Registry
from app.core.runner import run_agent
from app.db.models import Approval, ChangeRecord, Job, McpServer, Message, User
from app.db.repositories import save_customer, sync_agents
from app.queue.handlers import WorkerContext, dispatch
from app.queue.jobs import EXECUTE_APPROVAL, RESUME_RUN
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_runner import agent_with

SECRET = "SECRET-mcp-token-value"
ADMIN = {"X-API-Key": "test-key"}


class Fake:
    def __init__(self) -> None:
        self.deleted: list[int] = []
        self.seen_auth: set[str] = set()
        self.server = MCPServer("fake")
        self.app = None

        @self.server.tool(annotations=ToolAnnotations(read_only_hint=True))
        def lookup(contact_id: int) -> str:
            """Look up a contact."""
            return f"contact {contact_id}: Noa " + "x" * 50_000 if contact_id == 99 else f"contact {contact_id}: Noa"

        @self.server.tool(annotations=ToolAnnotations(destructive_hint=True))
        def delete(contact_id: int, reason: str = "") -> str:
            """Delete a contact."""
            self.deleted.append(contact_id)
            return f"deleted {contact_id} {reason}"

        @self.server.tool()
        def fail() -> str:
            raise ValueError("the record is locked")


@pytest.fixture
async def fake(monkeypatch):
    found = Fake()
    app = found.server.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    async def recording(scope, receive, send):
        found.seen_auth.add(dict(scope["headers"]).get(b"authorization", b"").decode())
        await app(scope, receive, send)

    monkeypatch.setattr(
        mcp_client, "http_client",
        lambda headers: httpx2.AsyncClient(transport=httpx2.ASGITransport(app=recording), headers=headers),
    )
    # The server's task group must start and stop in one task, which a fixture does not promise.
    import asyncio

    ready, done = asyncio.Event(), asyncio.Event()

    async def serve():
        async with found.server.session_manager.run():
            ready.set()
            await done.wait()

    task = asyncio.create_task(serve())
    await ready.wait()
    yield found
    done.set()
    await task


async def _added(api, **changes):
    client, application = api
    factory = application.state.session_factory
    async with factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=["office-assistant"], sources=[])
        session.add(User(id="dana", customer_id="acme_test", name="Dana", role="admin", allowed_agents=[]))
        await session.commit()
    body = {"name": "crm", "url": "http://localhost/mcp", "auth_type": "bearer", "secret": SECRET, **changes}
    saved = await client.post("/mcp-servers/acme_test", json=body, headers=ADMIN)
    assert saved.status_code == 200, saved.text
    return client, application, factory, saved


async def _run(application, session, gemini, *, user_id: str | None = "dana"):
    return await run_agent(
        session=session, agent=agent_with(), settings=application.state.settings, registry=application.state.registry,
        gemini=gemini, agents={}, customer_id="acme_test", conversation_id=None, user_id=user_id,
        message="Go", task=None, context=None, trigger="chat",
    )


async def _response(session, run_id: str) -> dict:
    rows = await session.scalars(select(Message).where(Message.run_id == run_id, Message.type == "function_response"))
    return rows.first().content["result"]


async def test_listing_toggling_and_the_secret(api, fake):
    client, _application, factory, saved = await _added(api)
    row = saved.json()
    assert row["last_error"] == "" and row["has_secret"]
    tools = {item["name"]: item for item in row["tools"]}
    assert set(tools) == {"lookup", "delete", "fail"} and all(item["enabled"] for item in tools.values())
    assert tools["lookup"]["read_only"] and not tools["delete"]["read_only"] and not tools["fail"]["read_only"]
    assert tools["lookup"]["input_schema"]["properties"]["contact_id"]["type"] == "integer"
    assert f"Bearer {SECRET}" in fake.seen_auth

    path = f"/mcp-servers/acme_test/{row['id']}"
    off = await client.patch(f"{path}/tools", json={"name": "delete", "enabled": False}, headers=ADMIN)
    again = await client.post(f"{path}/refresh", json={}, headers=ADMIN)
    listed = await client.get("/mcp-servers/acme_test", headers=ADMIN)
    assert {item["name"]: item["enabled"] for item in again.json()["tools"]}["delete"] is False
    for response in (saved, off, again, listed):
        assert SECRET not in response.text and "secret_enc" not in response.text
    async with factory() as session:
        server = await session.scalar(select(McpServer))
        assert server.secret_enc and SECRET not in server.secret_enc
        specs = await mcp_client.company_specs(session, _application.state.settings, "acme_test")
        assert {spec.name for spec in specs} == {"crm__lookup", "crm__fail"}
        from app.core.company_data import delete_company, export_company

        with zipfile.ZipFile(io.BytesIO(await export_company(session, "acme_test"))) as archive:
            exported = "".join(archive.read(name).decode() for name in archive.namelist())
        assert "http://localhost/mcp" in exported
        assert SECRET not in exported and server.secret_enc not in exported
        await delete_company(session, "acme_test")
        assert await session.scalar(select(McpServer)) is None


async def test_a_read_only_call_runs_and_errors_are_short(api, fake):
    _client, application, factory, _saved = await _added(api)
    async with factory() as session:
        gemini = FakeGemini([call_response("crm__lookup", {"contact_id": 7}, "c1"), text_response("Noa.")])
        done = await _run(application, session, gemini)
        assert done.pending_approvals == []
        assert (await _response(session, done.run_id))["output"] == "contact 7: Noa"
        assert "crm__lookup" in {spec.name for spec in gemini.calls[0]["declarations"]}
        assert await session.scalar(select(ChangeRecord)) is None

        big = await _run(application, session, FakeGemini([call_response("crm__lookup", {"contact_id": 99}, "c2"), text_response("ok")]))
        result = await _response(session, big.run_id)
        assert result["truncated"] and len(result["output"]) < application.state.settings.tool_result_max_chars

        [spec] = [s for s in await mcp_client.company_specs(session, application.state.settings, "acme_test") if s.name == "crm__fail"]
        error = (await spec.implementation(None))["error"]
        assert error and len(error) <= 300


async def test_a_destructive_call_waits_for_approval(api, fake):
    _client, application, factory, _saved = await _added(api)
    async with factory() as session:
        gemini = FakeGemini([call_response("crm__delete", {"contact_id": 7, "reason": "dup"}, "d1"), text_response("Waiting.")])
        done = await _run(application, session, gemini)
        assert fake.deleted == [] and len(done.pending_approvals) == 1
        approval = await session.get(Approval, done.pending_approvals[0])
        assert approval.payload["args"] == {"contact_id": 7, "reason": "dup"}  # the tool's own "reason" is kept
        approval = await execute_approval(
            session, approval, decided_by="dana", registry=application.state.registry,
            settings=application.state.settings, gemini=None, agents={},
        )
        assert approval.status == "executed" and fake.deleted == [7]
        change = await session.scalar(select(ChangeRecord))
        assert change.tool == "crm__delete" and not change.reversible


async def test_a_write_rule_can_allow_a_destructive_call(api, fake):
    client, application, factory, _saved = await _added(api)
    from app.db.models import CustomerConfig

    async with factory() as session:
        config = await session.get(CustomerConfig, "acme_test")
        if config is None:
            config = CustomerConfig(customer_id="acme_test")
            session.add(config)
        config.write_policy = {"rules": [{"match": {"tool": "crm__delete"}, "decision": "auto"}]}
        await session.commit()
        done = await _run(application, session, FakeGemini([call_response("crm__delete", {"contact_id": 3}, "d2"), text_response("Done.")]))
        assert done.pending_approvals == [] and fake.deleted == [3]
        assert not (await session.scalar(select(ChangeRecord))).reversible


async def test_visitors_never_see_connected_tools(api, fake):
    _client, application, factory, _saved = await _added(api)
    async with factory() as session:
        gemini = FakeGemini([call_response("crm__lookup", {"contact_id": 7}, "v1"), text_response("Sorry.")])
        done = await _run(application, session, gemini, user_id=None)
        assert not any("__" in spec.name for call in gemini.calls for spec in call["declarations"])
        assert "not allowed" in (await _response(session, done.run_id))["error"]


async def test_only_a_platform_admin_manages_servers(api, fake):
    client, application, factory, _saved = await _added(api)
    from app.staff.sessions import open_staff_session

    async with factory() as session:
        dana = {"X-Staff-Session": await open_staff_session(session, user_id="dana", customer_id="acme_test", platform_admin=False)}
    assert (await client.get("/mcp-servers/acme_test", headers=dana)).status_code == 403
    bad = await client.post("/mcp-servers/acme_test", json={"name": "a__b", "url": "http://localhost/mcp"}, headers=ADMIN)
    assert bad.status_code == 400


async def test_an_approved_call_resumes_the_run_and_the_assistant_answers(api, fake):
    client, application, factory, _saved = await _added(api)
    async with factory() as session:
        done = await _run(application, session, FakeGemini([call_response("crm__delete", {"contact_id": 7}, "d1"), text_response("Waiting.")]))
        from app.staff.sessions import open_staff_session

        dana = {"X-Staff-Session": await open_staff_session(session, user_id="dana", customer_id="acme_test", platform_admin=False)}
    gemini = FakeGemini([text_response("Contact 7 is gone.")])
    ctx = WorkerContext(
        settings=application.state.settings, registry=application.state.registry, gemini=gemini,
        agents={"office-assistant": agent_with()}, worker_id="test",
    )
    approved = await client.post(f"/staff/approvals/{done.pending_approvals[0]}/approve", json={"edits": {}}, headers=dana)
    assert approved.status_code == 200, approved.text
    async with factory() as session:
        for kind in (EXECUTE_APPROVAL, RESUME_RUN):
            job = await session.scalar(select(Job).where(Job.kind == kind))
            await dispatch(session, job, ctx)
        rows = list(await session.scalars(select(Message).where(Message.conversation_id == done.conversation_id)))
    assert fake.deleted == [7]
    assert "Contact 7 is gone." in [row.content.get("text") for row in rows if row.role == "model"]
    [hidden] = [row for row in rows if row.content.get("internal")]
    assert "deleted 7" in hidden.content["text"]
    assert "deleted 7" in str(gemini.calls[0]["contents"])


async def test_the_read_only_override(api, fake):
    client, application, factory, saved = await _added(api)
    path = f"/mcp-servers/acme_test/{saved.json()['id']}"
    # The default is the server's readOnlyHint: true is on, missing or false is off.
    assert {item["name"]: item["read_only"] for item in saved.json()["tools"]} == {"lookup": True, "delete": False, "fail": False}
    for name, value in (("delete", True), ("lookup", False)):
        changed = await client.patch(f"{path}/tools", json={"name": name, "read_only": value}, headers=ADMIN)
        assert changed.status_code == 200, changed.text
    again = await client.post(f"{path}/refresh", json={}, headers=ADMIN)
    tools = {item["name"]: item for item in again.json()["tools"]}
    assert tools["delete"]["read_only"] and not tools["lookup"]["read_only"] and tools["delete"]["enabled"]
    async with factory() as session:
        ran = await _run(application, session, FakeGemini([call_response("crm__delete", {"contact_id": 4}, "r1"), text_response("Done.")]))
        assert ran.pending_approvals == [] and fake.deleted == [4]
        assert await session.scalar(select(ChangeRecord)) is None
        held = await _run(application, session, FakeGemini([call_response("crm__lookup", {"contact_id": 7}, "r2"), text_response("Waiting.")]))
        assert len(held.pending_approvals) == 1
