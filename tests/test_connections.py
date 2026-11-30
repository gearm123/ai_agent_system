"""Google and Microsoft consent screens. The token stays on the company."""

import pytest
from urllib.parse import parse_qs, urlparse

from app.db.models import CustomerConnection
from app.oauth.flow import GrantedLogin


async def _company(client, customer_id: str = "plant") -> None:
    saved = await client.put(
        f"/customers/{customer_id}",
        headers={"X-API-Key": "test-key"},
        json={"name": "Plant", "agents": ["office-assistant"], "sources": ["uploads"]},
    )
    assert saved.status_code == 200


@pytest.mark.asyncio
async def test_consent_url_requires_the_oauth_client(api):
    client, _application = api
    await _company(client)
    missing = await client.post(
        "/customers/plant/connections/google",
        headers={"X-API-Key": "test-key"},
        json={"sources": ["drive"]},
    )
    assert missing.status_code == 400
    assert "GOOGLE_OAUTH_CLIENT_ID" in missing.json()["detail"]


@pytest.mark.asyncio
async def test_google_and_microsoft_consent_urls_name_the_requested_sources(api):
    client, application = api
    await _company(client)
    application.state.settings.google_oauth_client_id = "google-client"
    application.state.settings.google_oauth_client_secret = "google-secret"
    application.state.settings.microsoft_oauth_client_id = "ms-client"
    application.state.settings.microsoft_oauth_client_secret = "ms-secret"
    application.state.settings.public_base_url = "http://127.0.0.1:8000"
    google = await client.post(
        "/customers/plant/connections/google",
        headers={"X-API-Key": "test-key"},
        json={"sources": ["drive", "gmail", "google_calendar"]},
    )
    assert google.status_code == 200
    google_url = google.json()["url"]
    assert google_url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    google_query = parse_qs(urlparse(google_url).query)
    scope = google_query["scope"][0]
    assert "https://www.googleapis.com/auth/drive" in scope
    assert "https://www.googleapis.com/auth/gmail.readonly" in scope
    assert "https://www.googleapis.com/auth/gmail.send" in scope
    assert "https://www.googleapis.com/auth/calendar.readonly" in scope
    assert google_query["include_granted_scopes"] == ["true"]
    assert google_query["prompt"] == ["consent"]
    assert google_query["redirect_uri"] == ["http://127.0.0.1:8000/connections/google/callback"]
    microsoft = await client.post(
        "/customers/plant/connections/microsoft",
        headers={"X-API-Key": "test-key"},
        json={"sources": ["outlook_calendar"]},
    )
    assert microsoft.status_code == 200
    microsoft_url = microsoft.json()["url"]
    assert microsoft_url.startswith("https://login.microsoftonline.com/common/oauth2/v2.0/authorize?")
    microsoft_query = parse_qs(urlparse(microsoft_url).query)
    assert "Calendars.Read" in microsoft_query["scope"][0]
    wrong = await client.post(
        "/customers/plant/connections/google",
        headers={"X-API-Key": "test-key"},
        json={"sources": ["outlook_mail"]},
    )
    assert wrong.status_code == 400


@pytest.mark.asyncio
async def test_callback_stores_the_refresh_token_and_enables_the_source(api, monkeypatch):
    client, application = api
    await _company(client)
    application.state.settings.google_oauth_client_id = "google-client"
    application.state.settings.google_oauth_client_secret = "google-secret"

    async def fake_exchange(settings, platform, code):
        assert code == "one-time-code"
        assert platform == "google"
        return GrantedLogin("refresh-1", "openid email https://www.googleapis.com/auth/drive", "owner@plant.test")

    monkeypatch.setattr("app.api.connections.exchange_code", fake_exchange)
    started = await client.post(
        "/customers/plant/connections/google",
        headers={"X-API-Key": "test-key"},
        json={"sources": ["drive"]},
    )
    state = parse_qs(urlparse(started.json()["url"]).query)["state"][0]
    callback = await client.get(
        "/connections/google/callback",
        params={"code": "one-time-code", "state": state},
        follow_redirects=False,
    )
    assert callback.status_code == 302
    assert "connected=google" in callback.headers["location"]
    listed = await client.get("/customers/plant/connections", headers={"X-API-Key": "test-key"})
    google = listed.json()[0]
    assert google["connected"] is True
    assert google["account_email"] == "owner@plant.test"
    assert google["sources"] == ["drive"]
    assert "refresh" not in listed.text
    company = await client.get("/customers/plant", headers={"X-API-Key": "test-key"})
    assert "drive" in company.json()["sources"]
    async with application.state.session_factory() as session:
        stored = await session.get(CustomerConnection, ("plant", "google"))
        from app.security.crypto import decrypt_text

        assert decrypt_text(application.state.settings, stored.refresh_token) == "refresh-1"
        assert stored.refresh_token != "refresh-1"


@pytest.mark.asyncio
async def test_callback_stores_gmail_send_and_marks_it_available(api, monkeypatch):
    client, application = api
    await _company(client)
    application.state.settings.google_oauth_client_id = "google-client"
    application.state.settings.google_oauth_client_secret = "google-secret"
    granted_scopes = "openid email https://www.googleapis.com/auth/drive https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/calendar.readonly"

    async def fake_exchange(settings, platform, code):
        return GrantedLogin("refresh-send", granted_scopes, "owner@plant.test")

    monkeypatch.setattr("app.api.connections.exchange_code", fake_exchange)
    started = await client.post(
        "/customers/plant/connections/google",
        headers={"X-API-Key": "test-key"},
        json={"sources": ["drive", "gmail", "google_calendar"]},
    )
    state = parse_qs(urlparse(started.json()["url"]).query)["state"][0]
    callback = await client.get(
        "/connections/google/callback",
        params={"code": "one-time-code", "state": state},
        follow_redirects=False,
    )
    assert callback.status_code == 302
    listed = await client.get("/customers/plant/connections", headers={"X-API-Key": "test-key"})
    google = next(item for item in listed.json() if item["platform"] == "google")
    assert google["connected"] is True
    assert google["can_send"] is True
    async with application.state.session_factory() as session:
        stored = await session.get(CustomerConnection, ("plant", "google"))
        assert "https://www.googleapis.com/auth/gmail.send" in stored.scopes
