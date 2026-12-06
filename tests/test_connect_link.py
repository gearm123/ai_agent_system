"""The customer's Google connect link, and the platform admin's monitoring numbers."""

from __future__ import annotations

import time
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest

from app.db.models import AgentRun, Conversation, CustomerConnection, GeminiCall, Message, SourceSync, User, utcnow
from app.oauth.flow import GrantedLogin
from tests.test_onboarding import NEW, URL, _created, _session


async def _linked(api, monkeypatch, email="owner@bakery.example"):
    client, application = api
    root = await _created(client, application)
    assert (await client.post("/staff/onboarding", headers=root, json={**NEW, "name": "Other"})).status_code == 200
    settings = application.state.settings
    settings.google_oauth_client_id, settings.google_oauth_client_secret = "google-client", "google-secret"
    granted = {"email": email}

    async def exchange(*_args):
        return GrantedLogin("refresh", "openid", granted["email"])

    monkeypatch.setattr("app.api.connect_link.exchange_code", exchange)
    made = (await client.post(f"{URL}/google-link", headers=root)).json()
    client.cookies.clear()  # the customer's own browser
    return client, application, root, urlparse(made["url"]).path, granted


async def _consent(client, path: str) -> str:
    sent = await client.get(f"{path}/go")
    assert sent.status_code == 302, sent.text
    query = parse_qs(urlparse(sent.headers["location"]).query)
    assert query["prompt"] == ["select_account consent"]
    return query["state"][0]


async def _connection(application, company: str):
    async with application.state.session_factory() as session:
        return await session.get(CustomerConnection, (company, "google"))


@pytest.mark.asyncio
async def test_the_customer_connects_their_own_company_once(api, monkeypatch):
    client, application, root, path, _granted = await _linked(api, monkeypatch)
    page = await client.get(path)
    assert page.status_code == 200 and "Noa Bakery" in page.text
    assert "החיבור" in (await client.get(path, headers={"Accept-Language": "he-IL"})).text
    state = await _consent(client, path)
    done = await client.get("/connections/google/callback", params={"state": state, "code": "c"})
    assert done.status_code == 200 and "Connected, thank you" in done.text
    assert (await _connection(application, "noa-bakery")).account_email == "owner@bakery.example"
    assert await _connection(application, "other") is None
    row = (await client.get(URL, headers=root)).json()
    assert row["google_email"] == "owner@bakery.example" and row["google_connected_at"]
    assert (await client.get(path)).status_code == 410  # used
    assert (await client.get("/connections/google/callback", params={"state": state, "code": "c"})).status_code == 410


@pytest.mark.asyncio
async def test_a_link_is_signed_expires_and_can_be_revoked(api, monkeypatch):
    client, application, root, path, _granted = await _linked(api, monkeypatch)
    again = (await client.post(f"{URL}/google-link", headers=root)).json()
    assert urlparse(again["url"]).path == path  # copying again gives the same link
    client.cookies.clear()
    other = (await client.post("/staff/onboarding/other/google-link", headers=root)).json()
    client.cookies.clear()
    body, digest = path.rsplit("/", 1)[1].split(".")
    foreign = urlparse(other["url"]).path.rsplit("/", 1)[1].split(".")[0]
    for token in (f"{body}.{'0' * 64}", f"{foreign}.{digest}", "nonsense"):
        assert (await client.get(f"/connect/google/{token}")).status_code == 410, token
    state = await _consent(client, path)
    later = time.time() + 8 * 86400
    with monkeypatch.context() as clock:
        clock.setattr("app.api.connect_link.time.time", lambda: later)
        assert (await client.get(path)).status_code == 410
    assert (await client.delete(f"{URL}/google-link", headers=root)).json()["url"] == ""
    client.cookies.clear()
    assert (await client.get(path)).status_code == 410
    back = await client.get("/connections/google/callback", params={"state": state, "code": "c"})
    assert back.status_code == 410 and await _connection(application, "noa-bakery") is None


@pytest.mark.asyncio
async def test_the_admins_own_account_is_not_attached(api, monkeypatch):
    client, application, root, path, granted = await _linked(api, monkeypatch, email="Boss@platform.example")
    async with application.state.session_factory() as session:
        (await session.get(User, "root")).email = "boss@platform.example"
        await session.commit()
    state = await _consent(client, path)
    refused = await client.get("/connections/google/callback", params={"state": state, "code": "c"})
    assert refused.status_code == 403 and await _connection(application, "noa-bakery") is None
    # Nor from a browser that is signed in as the platform admin, nor through the staff Sources page.
    granted["email"] = "private@mail.example"
    client.cookies.set("staff_session", root["X-Staff-Session"])
    assert (await client.get(path)).status_code == 403
    assert (await client.get("/connections/google/callback", params={"state": state, "code": "c"})).status_code == 403
    client.cookies.clear()
    assert (await client.post("/staff/sources/google/connect", headers=root)).status_code == 403
    assert await _connection(application, "noa-bakery") is None
    admin = await _session(application, "dana", "admin", "noa-bakery")
    assert (await client.post(f"{URL}/google-link", headers=admin)).status_code == 403
    assert (await client.delete(f"{URL}/google-link", headers=admin)).status_code == 403


@pytest.mark.asyncio
async def test_monitoring_keeps_two_companies_apart(api):
    client, application = api
    root = await _created(client, application)
    await client.post("/staff/onboarding", headers=root, json={**NEW, "name": "Other"})
    await client.post("/staff/onboarding", headers=root, json={**NEW, "name": "Quiet"})
    old = utcnow() - timedelta(days=30)
    async with application.state.session_factory() as session:
        for company, count, cost in (("noa-bakery", 2, 0.25), ("other", 1, 4.0)):
            for index, when in enumerate([utcnow()] * count + [old]):
                key = f"{company}-{index}"
                session.add(Conversation(
                    id=key, customer_id=company, agent_name="office-assistant",
                    handled_by="human" if index == 0 else "agent",
                ))
                await session.flush()
                session.add(Message(conversation_id=key, seq=1, role="user", type="text", content={}, created_at=when))
                session.add(AgentRun(
                    id=key, customer_id=company, agent_name="office-assistant", conversation_id=key,
                    trigger="chat", status="failed", started_at=when,
                ))
                await session.flush()
                session.add(GeminiCall(
                    run_id=key, conversation_id=key, call_number=1, started_at=when, finished_at=when,
                    model="m", cost=cost,
                ))
        session.add(SourceSync(customer_id="other", source="website", status="failed"))
        await session.commit()
    rows = {row["company_id"]: row["monitoring"] for row in (await client.get("/staff/onboarding", headers=root)).json()}

    def numbers(company):
        row = rows[company]
        assert bool(row["last_activity"]) == (company != "quiet")
        return tuple(row[name] for name in ("conversations", "handoffs", "failed_runs", "sync_errors", "cost"))

    assert numbers("noa-bakery") == (2, 1, 2, 0, 0.5)
    assert numbers("other") == (1, 1, 1, 1, 4.0)
    assert numbers("quiet") == (0, 0, 0, 0, 0)
    assert [rows[name]["telegram"] for name in ("noa-bakery", "other", "quiet")] == [0, 0, 0]


async def _microsoft_linked(api, monkeypatch, email="owner@bakery.example"):
    client, application = api
    root = await _created(client, application)
    settings = application.state.settings
    settings.microsoft_oauth_client_id, settings.microsoft_oauth_client_secret = "ms-client", "ms-secret"
    granted = {"email": email}

    async def exchange(_settings, platform, _code):
        assert platform == "microsoft"
        return GrantedLogin("refresh", "Mail.ReadWrite", granted["email"])

    monkeypatch.setattr("app.api.connect_link.exchange_code", exchange)
    made = (await client.post(f"{URL}/microsoft-link", headers=root)).json()
    google = (await client.post(f"{URL}/google-link", headers=root)).json() if settings.google_oauth_configured else {}
    client.cookies.clear()
    return client, application, root, urlparse(made["url"]).path, granted, google


@pytest.mark.asyncio
async def test_the_microsoft_link_connects_microsoft_only(api, monkeypatch):
    client, application, root, path, _granted, _google = await _microsoft_linked(api, monkeypatch)
    assert path.startswith("/connect/microsoft/")
    page = await client.get(path)
    assert page.status_code == 200 and "Noa Bakery" in page.text and "Microsoft" in page.text
    assert "חשבון Microsoft" in (await client.get(path, headers={"Accept-Language": "he"})).text
    sent = await client.get(f"{path}/go")
    assert sent.status_code == 302 and sent.headers["location"].startswith("https://login.microsoftonline.com/")
    query = parse_qs(urlparse(sent.headers["location"]).query)
    scopes = query["scope"][0].split()
    for wanted in ("User.Read", "offline_access", "Mail.ReadWrite", "Mail.Send", "Calendars.ReadWrite", "Files.ReadWrite.All", "Sites.Read.All"):
        assert wanted in scopes
    done = await client.get("/connections/microsoft/callback", params={"state": query["state"][0], "code": "c"})
    assert done.status_code == 200 and "Connected, thank you" in done.text
    async with application.state.session_factory() as session:
        assert (await session.get(CustomerConnection, ("noa-bakery", "microsoft"))).account_email == "owner@bakery.example"
        assert await session.get(CustomerConnection, ("noa-bakery", "google")) is None
    state = (await client.get(f"{URL}", headers=root)).json()
    assert state["microsoft"] is True and state["microsoft_email"] == "owner@bakery.example" and state["google"] is False
    assert (await client.get(path)).status_code == 410  # used once


@pytest.mark.asyncio
async def test_a_link_only_opens_on_its_own_platform(api, monkeypatch):
    client, application, root, path, _granted, _google = await _microsoft_linked(api, monkeypatch)
    token = path.rsplit("/", 1)[1]
    assert (await client.get(f"/connect/google/{token}")).status_code == 410
    assert (await client.get(f"/connect/other/{token}")).status_code == 404
    client.cookies.set("staff_session", root["X-Staff-Session"])
    assert (await client.get(path)).status_code == 403  # a platform admin's own browser
    client.cookies.clear()
    assert (await client.delete(f"{URL}/microsoft-link", headers=root)).json()["url"] == ""
    client.cookies.clear()
    assert (await client.get(path)).status_code == 410


@pytest.mark.asyncio
async def test_the_admins_microsoft_account_is_not_attached(api, monkeypatch):
    client, application, _root, path, _granted, _google = await _microsoft_linked(api, monkeypatch, email="Boss@platform.example")
    async with application.state.session_factory() as session:
        (await session.get(User, "root")).email = "boss@platform.example"
        await session.commit()
    sent = await client.get(f"{path}/go")
    state = parse_qs(urlparse(sent.headers["location"]).query)["state"][0]
    refused = await client.get("/connections/microsoft/callback", params={"state": state, "code": "c"})
    assert refused.status_code == 403
    async with application.state.session_factory() as session:
        assert await session.get(CustomerConnection, ("noa-bakery", "microsoft")) is None


@pytest.mark.asyncio
async def test_the_sources_page_lists_onedrive_and_excel_as_not_set_up(api):
    client, application = api
    root = await _created(client, application)
    shown = {row["source"]: row for row in (await client.get("/staff/sources", headers=root)).json()["sources"]}
    for name in ("onedrive", "excel"):
        assert shown[name]["status"] == "not_set_up" and shown[name]["enabled"] is False
