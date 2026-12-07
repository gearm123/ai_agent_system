"""OAuth sign-in for an MCP server: a mocked authorization server in front of a real MCP server in this process."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import select

from app.connectors import mcp_client, mcp_oauth
from app.core.approvals import execute_approval
from app.db.models import Approval, ChangeRecord, McpServer
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_mcp import ADMIN, Fake, _added, _response, _run

URL = "http://localhost/mcp"
CALLBACK = "/mcp-oauth/callback"


class Provider:
    """Metadata, registration and tokens, and the bearer check in front of the MCP server."""

    def __init__(self, app) -> None:
        self.app = app
        self.registers = True
        self.registrations: list[dict] = []
        self.token_requests: list[dict] = []
        self.valid: set[str] = set()
        self.refresh = ""
        self.challenge = ""
        self.issued = 0
        self.expires_in = 3600

    async def __call__(self, scope, receive, send):
        path, headers = scope["path"], dict(scope["headers"])
        body, more = b"", True
        while more:
            message = await receive()
            body += message.get("body", b"")
            more = message.get("more_body", False)
        if path == "/.well-known/oauth-protected-resource/mcp":
            return await self._json(send, 200, {"resource": URL, "authorization_servers": ["http://localhost"]})
        if path == "/.well-known/oauth-authorization-server":
            return await self._json(send, 200, {
                "issuer": "http://localhost",
                "authorization_endpoint": "http://localhost/authorize",
                "token_endpoint": "http://localhost/token",
                "response_types_supported": ["code"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
                **({"registration_endpoint": "http://localhost/register"} if self.registers else {}),
            })
        if path == "/register":
            asked = json.loads(body)
            self.registrations.append(asked)
            return await self._json(send, 201, {**asked, "client_id": "dyn-client"})
        if path == "/token":
            return await self._token(send, {key: value[0] for key, value in parse_qs(body.decode()).items()})
        token = headers.get(b"authorization", b"").decode().removeprefix("Bearer ")
        if token not in self.valid:
            challenge = b'Bearer resource_metadata="http://localhost/.well-known/oauth-protected-resource/mcp"'
            return await self._json(send, 401, {"error": "invalid_token"}, [(b"www-authenticate", challenge)])
        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)

    async def _token(self, send, form: dict) -> None:
        self.token_requests.append(form)
        if form["grant_type"] == "authorization_code":
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            good = form["code"] == "the-code" and base64.urlsafe_b64encode(digest).decode().rstrip("=") == self.challenge
        else:
            good = bool(self.refresh) and form["refresh_token"] == self.refresh
        if not good:
            return await self._json(send, 400, {"error": "invalid_grant"})
        self.issued += 1
        access, self.refresh = f"SECRET-access-{self.issued}", f"SECRET-refresh-{self.issued}"
        self.valid = {access}
        await self._json(send, 200, {
            "access_token": access, "token_type": "Bearer", "expires_in": self.expires_in, "refresh_token": self.refresh,
        })

    @staticmethod
    async def _json(send, status: int, body: dict, headers: list | None = None) -> None:
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), *(headers or [])]})
        await send({"type": "http.response.body", "body": json.dumps(body).encode()})


@pytest.fixture
async def provider(monkeypatch):
    fake = Fake()
    app = fake.server.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    found = Provider(app)
    found.fake = fake
    transport = httpx2.ASGITransport(app=found)
    monkeypatch.setattr(mcp_client, "http_client", lambda headers: httpx2.AsyncClient(transport=transport, headers=headers))
    monkeypatch.setattr(mcp_oauth, "http_client", lambda: httpx2.AsyncClient(transport=transport))
    ready, done = asyncio.Event(), asyncio.Event()

    async def serve():
        async with fake.server.session_manager.run():
            ready.set()
            await done.wait()

    task = asyncio.create_task(serve())
    await ready.wait()
    yield found
    done.set()
    await task


async def _oauth_server(api, **changes):
    client, application, factory, saved = await _added(api, auth_type="oauth", secret="", **changes)
    return client, application, factory, saved.json(), f"/mcp-servers/acme_test/{saved.json()['id']}"


async def _consent(client, provider, path):
    """Make the link, open it and go to the consent screen. Returns the query the provider would see."""
    made = await client.post(f"{path}/link", json={}, headers=ADMIN)
    assert made.status_code == 200, made.text
    link = urlsplit(made.json()["link"]["url"]).path
    assert "crm" in (await client.get(link)).text
    sent = await client.get(f"{link}/go")
    assert sent.status_code == 302, sent.text
    where = urlsplit(sent.headers["location"])
    assert where.path == "/authorize"
    query = {key: value[0] for key, value in parse_qs(where.query).items()}
    provider.challenge = query["code_challenge"]
    return link, query


async def _connected(api, provider):
    client, application, factory, _row, path = await _oauth_server(api)
    _link, query = await _consent(client, provider, path)
    done = await client.get(CALLBACK, params={"code": "the-code", "state": query["state"]})
    assert done.status_code == 200, done.text
    return client, application, factory, path


async def _listed(client):
    [row] = (await client.get("/mcp-servers/acme_test", headers=ADMIN)).json()
    return row


async def _lookup(application, factory) -> dict:
    async with factory() as session:
        gemini = FakeGemini([call_response("crm__lookup", {"contact_id": 7}, "c1"), text_response("ok")])
        ran = await _run(application, session, gemini)
        return await _response(session, ran.run_id)


async def test_discovery_registration_pkce_and_the_callback(api, provider):
    client, application, factory, row, path = await _oauth_server(api)
    assert row["status"] == "" and row["tools"] == [] and row["last_error"] == ""

    link, query = await _consent(client, provider, path)
    [registration] = provider.registrations
    assert registration["redirect_uris"] == [query["redirect_uri"]] and query["redirect_uri"].endswith(CALLBACK)
    assert query["client_id"] == "dyn-client" and query["code_challenge_method"] == "S256" and query["resource"] == URL

    forged = await client.get(CALLBACK, params={"code": "the-code", "state": query["state"] + "0"})
    assert forged.status_code == 410 and provider.token_requests == []
    done = await client.get(CALLBACK, params={"code": "the-code", "state": query["state"]})
    assert done.status_code == 200, done.text
    assert provider.token_requests[0]["resource"] == URL
    assert (await client.get(link)).status_code == 410  # one connection per link
    assert (await client.get(CALLBACK, params={"code": "the-code", "state": query["state"]})).status_code == 410

    listed = await client.get("/mcp-servers/acme_test", headers=ADMIN)
    [row] = listed.json()
    assert row["status"] == "connected" and {tool["name"] for tool in row["tools"]} == {"lookup", "delete", "fail"}
    assert "SECRET-" not in listed.text
    async with factory() as session:
        server = await session.scalar(select(McpServer))
        assert server.secret_enc.startswith("gAAAA") and "SECRET-" not in server.secret_enc
    assert (await _lookup(application, factory))["output"] == "contact 7: Noa"


async def test_a_rejected_code_shows_an_error(api, provider):
    client, _application, _factory, _row, path = await _oauth_server(api)
    _link, query = await _consent(client, provider, path)
    failed = await client.get(CALLBACK, params={"code": "wrong", "state": query["state"]})
    assert failed.status_code == 400
    row = await _listed(client)
    assert row["status"] == "error" and row["last_error"] and row["link"]["url"]  # the link can be retried


async def test_the_token_is_refreshed_when_expired_and_on_401(api, provider):
    provider.expires_in = 1  # already inside the refresh margin
    client, application, factory, _path = await _connected(api, provider)
    assert (await _lookup(application, factory))["output"] == "contact 7: Noa"
    assert provider.token_requests[-1]["grant_type"] == "refresh_token"

    provider.expires_in = 3600
    await _lookup(application, factory)
    before = len(provider.token_requests)
    await _lookup(application, factory)
    assert len(provider.token_requests) == before  # a good token is reused
    provider.valid = set()  # revoked early: only the 401 says so
    assert (await _lookup(application, factory))["output"] == "contact 7: Noa"
    assert len(provider.token_requests) == before + 1
    assert (await _listed(client))["status"] == "connected"


async def test_a_dead_refresh_token_shows_expired_and_disconnect_clears_it(api, provider):
    client, application, factory, path = await _connected(api, provider)
    provider.valid, provider.refresh = set(), ""
    assert "connected again" in (await _lookup(application, factory))["error"]
    assert (await _listed(client))["status"] == "expired"

    gone = await client.post(f"{path}/disconnect", json={}, headers=ADMIN)
    assert gone.json()["status"] == "" and len(gone.json()["tools"]) == 3
    async with factory() as session:
        assert (await session.scalar(select(McpServer))).secret_enc == ""
        assert await mcp_client.company_specs(session, application.state.settings, "acme_test") == []


async def test_read_only_override_and_approval_work_with_oauth(api, provider):
    client, application, factory, path = await _connected(api, provider)
    async with factory() as session:
        gemini = FakeGemini([call_response("crm__delete", {"contact_id": 7}, "d1"), text_response("Waiting.")])
        held = await _run(application, session, gemini)
        assert provider.fake.deleted == [] and len(held.pending_approvals) == 1
        provider.valid = set()  # the approved write refreshes first, and runs once
        approval = await execute_approval(
            session, await session.get(Approval, held.pending_approvals[0]), decided_by="dana",
            registry=application.state.registry, settings=application.state.settings, gemini=None, agents={},
        )
        assert approval.status == "executed" and provider.fake.deleted == [7]
        assert (await session.scalar(select(ChangeRecord))).tool == "crm__delete"

    changed = await client.patch(f"{path}/tools", json={"name": "delete", "read_only": True}, headers=ADMIN)
    assert changed.status_code == 200 and changed.json()["status"] == "connected"
    async with factory() as session:
        gemini = FakeGemini([call_response("crm__delete", {"contact_id": 8}, "d2"), text_response("Done.")])
        ran = await _run(application, session, gemini)
        assert ran.pending_approvals == [] and provider.fake.deleted == [7, 8]


async def test_a_server_without_registration_needs_the_admins_client(api, provider):
    provider.registers = False
    client, _application, _factory, _row, path = await _oauth_server(api)
    refused = await client.post(f"{path}/link", json={}, headers=ADMIN)
    assert refused.status_code == 400 and CALLBACK in refused.json()["detail"]

    body = {"name": "own", "url": URL, "auth_type": "oauth", "client_id": "app-1", "client_secret": "SECRET-app"}
    saved = await client.post("/mcp-servers/acme_test", json=body, headers=ADMIN)
    assert saved.status_code == 200 and "SECRET-app" not in saved.text
    own = f"/mcp-servers/acme_test/{saved.json()['id']}"
    made = await client.post(f"{own}/link", json={}, headers=ADMIN)
    link = urlsplit(made.json()["link"]["url"]).path
    query = parse_qs(urlsplit((await client.get(f"{link}/go")).headers["location"]).query)
    provider.challenge = query["code_challenge"][0]
    done = await client.get(CALLBACK, params={"code": "the-code", "state": query["state"][0]})
    assert done.status_code == 200 and provider.registrations == []
    assert provider.token_requests[-1]["client_id"] == "app-1"
    assert provider.token_requests[-1]["client_secret"] == "SECRET-app"


def test_the_monday_preset_only_prefills():
    """The presets are in the web app, which has no test runner, so this checks the source."""
    source = (Path(__file__).parents[1] / "web/src/pages/McpSection.tsx").read_text(encoding="utf-8")
    assert '["Monday", "https://mcp.monday.com/mcp"]' in source
    assert 'setForm({ ...form, url, auth_type: "oauth" })' in source
    assert source.lower().count("monday") == 2  # the preset's label and address, nothing else
