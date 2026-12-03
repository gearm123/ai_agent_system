"""Refresh tokens stay on the company that connected, and a revoked sign-in is visible."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.companies import CompanyCredentials, current_company, seal_token
from app.companies.events import flush_connection_events
from app.connectors.gmail import GmailClient
from app.connectors.google_calendar import CalendarClient
from app.connectors.google_drive import GoogleDriveClient
from app.connectors.microsoft_graph import GraphClient, GraphNotConfigured
from app.db.models import CustomerConnection, Notification, User
from tests.conftest import make_settings


def _server_settings():
    return make_settings(
        google_service_account_json='{"client_email":"server@example.com","token_uri":"https://oauth2.googleapis.com/token"}',
        google_delegated_user="server@example.com",
        drive_folders_json='{"Knowledge":"server-folder"}',
        microsoft_tenant_id="server-tenant",
        microsoft_client_id="server-id",
        microsoft_client_secret="server-secret",
        microsoft_user="server@example.com",
        google_oauth_client_id="app-id",
        google_oauth_client_secret="app-secret",
        microsoft_oauth_client_id="app-id",
        microsoft_oauth_client_secret="app-secret",
    )


def test_an_unconnected_company_does_not_use_server_credentials(monkeypatch):
    settings = _server_settings()
    connected = CompanyCredentials(
        customer_id="north",
        google_refresh_token="google-refresh",
        microsoft_refresh_token="ms-refresh",
    )
    bare = CompanyCredentials(customer_id="south")
    own = CompanyCredentials(
        customer_id="east",
        microsoft_tenant_id="east-tenant",
        microsoft_client_id="east-id",
        microsoft_client_secret="east-secret",
        microsoft_user="east@example.com",
    )
    calls = []

    def fake_post(url, data=None, timeout=None):
        calls.append(data or {})
        return SimpleNamespace(
            status_code=200,
            content=b"{}",
            json=lambda: {"access_token": "access-1"},
        )

    monkeypatch.setattr("app.connectors.microsoft_graph.httpx.post", fake_post)
    token = current_company.set(bare)
    try:
        assert GoogleDriveClient(settings).configured() is False
        assert GmailClient(settings).configured() is False
        assert CalendarClient(settings).configured() is False
        assert GraphClient(settings).configured() is False
        with pytest.raises(GraphNotConfigured):
            GraphClient(settings)._access_token()
    finally:
        current_company.reset(token)
    assert calls == []

    token = current_company.set(connected)
    try:
        assert GoogleDriveClient(settings).configured() is True
        assert GmailClient(settings).configured() is True
        assert CalendarClient(settings).configured() is True
        assert GraphClient(settings).configured() is True
    finally:
        current_company.reset(token)

    token = current_company.set(own)
    try:
        assert GraphClient(settings)._access_token() == "access-1"
    finally:
        current_company.reset(token)
    assert calls[0]["grant_type"] == "client_credentials"
    assert calls[0]["client_secret"] == "east-secret"
    assert "server-secret" not in str(calls)


@pytest.mark.asyncio
@pytest.mark.parents("north")
async def test_microsoft_rotated_refresh_token_is_saved(session, monkeypatch):
    settings = _server_settings()
    company = CompanyCredentials(customer_id="north", microsoft_refresh_token="ms-refresh")
    session.add(
        CustomerConnection(
            customer_id="north",
            platform="microsoft",
            refresh_token=seal_token(settings, "ms-refresh"),
            scopes="Mail.Read",
            account_email="owner@north.test",
            status="active",
        )
    )
    await session.commit()

    def fake_post(url, data=None, timeout=None):
        assert data["grant_type"] == "refresh_token"
        assert data["refresh_token"] == "ms-refresh"
        assert data["client_secret"] == "app-secret"
        return SimpleNamespace(
            status_code=200,
            content=b"{}",
            json=lambda: {"access_token": "access-1", "refresh_token": "rotated-1"},
        )

    monkeypatch.setattr("app.connectors.microsoft_graph.httpx.post", fake_post)
    token = current_company.set(company)
    try:
        assert GraphClient(settings)._access_token() == "access-1"
        assert company.microsoft_refresh_token == "rotated-1"
        await flush_connection_events(session, settings)
    finally:
        current_company.reset(token)
    stored = await session.get(CustomerConnection, ("north", "microsoft"))
    from app.security.crypto import decrypt_text

    assert decrypt_text(settings, stored.refresh_token) == "rotated-1"
    assert stored.status == "active"


@pytest.mark.asyncio
@pytest.mark.parents("north")
async def test_invalid_grant_marks_reconnect_and_notifies_an_admin_once(session, monkeypatch):
    settings = _server_settings()
    company = CompanyCredentials(customer_id="north", microsoft_refresh_token="ms-refresh")
    session.add(
        CustomerConnection(
            customer_id="north",
            platform="microsoft",
            refresh_token=seal_token(settings, "ms-refresh"),
            scopes="Mail.Read",
            status="active",
        )
    )
    session.add(User(id="ada", customer_id="north", name="Ada", role="admin", allowed_agents=[]))
    await session.commit()
    posts = {"n": 0}

    def fake_post(url, data=None, timeout=None):
        posts["n"] += 1
        return SimpleNamespace(
            status_code=400,
            content=b"{}",
            json=lambda: {"error": "invalid_grant", "error_description": "The refresh token was revoked."},
        )

    monkeypatch.setattr("app.connectors.microsoft_graph.httpx.post", fake_post)
    token = current_company.set(company)
    try:
        with pytest.raises(GraphNotConfigured, match="Microsoft needs to be reconnected"):
            GraphClient(settings)._access_token()
        await flush_connection_events(session, settings)
        with pytest.raises(GraphNotConfigured, match="Microsoft needs to be reconnected"):
            GraphClient(settings)._access_token()
        await flush_connection_events(session, settings)
    finally:
        current_company.reset(token)
    assert posts["n"] == 1
    stored = await session.get(CustomerConnection, ("north", "microsoft"))
    assert stored.status == "needs_reconnect"
    notes = list((await session.execute(select(Notification))).scalars())
    assert len(notes) == 1
    assert notes[0].user_id == "ada"
    assert notes[0].template == "connection_needs_reconnect"
    assert "Microsoft" in notes[0].body


@pytest.mark.asyncio
async def test_connections_list_shows_a_revoked_sign_in(api):
    client, application = api
    saved = await client.put(
        "/customers/plant",
        headers={"X-API-Key": "test-key"},
        json={"name": "Plant", "agents": ["office-assistant"]},
    )
    assert saved.status_code == 200
    async with application.state.session_factory() as session:
        session.add(
            CustomerConnection(
                customer_id="plant",
                platform="microsoft",
                refresh_token="sealed",
                scopes="Mail.Read",
                account_email="owner@plant.test",
                status="needs_reconnect",
            )
        )
        await session.commit()
    listed = await client.get("/customers/plant/connections", headers={"X-API-Key": "test-key"})
    microsoft = [row for row in listed.json() if row["platform"] == "microsoft"][0]
    assert microsoft["needs_reconnect"] is True
    assert microsoft["connected"] is False
