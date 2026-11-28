"""Signed OAuth state, a repeated consent, and the sync that follows a connection."""

from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import select

from app.db.models import CustomerConnection, Job
from app.oauth.flow import GrantedLogin, read_state
from app.security.crypto import decrypt_text
from tests.test_connections import _company


@pytest.mark.asyncio
async def test_google_consent_carries_offline_access_and_a_signed_state(api):
    client, application = api
    await _company(client)
    application.state.settings.google_oauth_client_id = "google-client"
    application.state.settings.google_oauth_client_secret = "google-secret"
    started = await client.post(
        "/customers/plant/connections/google",
        headers={"X-API-Key": "test-key"},
        json={"sources": ["drive"]},
    )
    assert started.status_code == 200
    query = parse_qs(urlparse(started.json()["url"]).query)
    assert query["access_type"] == ["offline"]
    assert query["prompt"] == ["consent"]
    payload = read_state(application.state.settings.api_key, query["state"][0], platform="google")
    assert payload["customer_id"] == "plant"
    assert payload["sources"] == ["drive"]
    assert payload["exp"] > payload.get("exp", 0) - 1


@pytest.mark.asyncio
async def test_tampered_and_expired_states_store_nothing(api, monkeypatch):
    client, application = api
    await _company(client)
    application.state.settings.google_oauth_client_id = "google-client"
    application.state.settings.google_oauth_client_secret = "google-secret"

    async def fake_exchange(settings, platform, code):
        return GrantedLogin("refresh-new", "drive", "owner@plant.test")

    monkeypatch.setattr("app.api.connections.exchange_code", fake_exchange)
    started = await client.post(
        "/customers/plant/connections/google",
        headers={"X-API-Key": "test-key"},
        json={"sources": ["drive"]},
    )
    state = parse_qs(urlparse(started.json()["url"]).query)["state"][0]
    tampered = state[:-1] + ("a" if state[-1] != "a" else "b")
    rejected = await client.get(
        "/connections/google/callback",
        params={"code": "one-time-code", "state": tampered},
        follow_redirects=False,
    )
    assert rejected.status_code == 400
    body, digest = state.rsplit(".", 1)
    import json
    import time
    from app.oauth.flow import _decode, _encode
    import hashlib
    import hmac

    payload = json.loads(_decode(body))
    payload["exp"] = int(time.time()) - 60
    expired_body = _encode(payload)
    expired_digest = hmac.new(application.state.settings.api_key.encode(), expired_body.encode(), hashlib.sha256).hexdigest()
    expired = await client.get(
        "/connections/google/callback",
        params={"code": "one-time-code", "state": f"{expired_body}.{expired_digest}"},
        follow_redirects=False,
    )
    assert expired.status_code == 400
    payload["customer_id"] = "other-plant"
    payload["exp"] = int(time.time()) + 600
    other_body = _encode(payload)
    other_digest = hmac.new(application.state.settings.api_key.encode(), other_body.encode(), hashlib.sha256).hexdigest()
    missing = await client.get(
        "/connections/google/callback",
        params={"code": "one-time-code", "state": f"{other_body}.{other_digest}"},
        follow_redirects=False,
    )
    assert missing.status_code == 404
    async with application.state.session_factory() as session:
        stored = await session.get(CustomerConnection, ("plant", "google"))
    assert stored is None


@pytest.mark.asyncio
async def test_reconsent_without_a_new_token_keeps_the_old_one_and_queues_sync(api, monkeypatch):
    client, application = api
    await _company(client)
    settings = application.state.settings
    settings.google_oauth_client_id = "google-client"
    settings.google_oauth_client_secret = "google-secret"
    tokens = iter(["refresh-1", ""])

    async def fake_exchange(settings, platform, code):
        return GrantedLogin(next(tokens), "drive", "owner@plant.test")

    monkeypatch.setattr("app.api.connections.exchange_code", fake_exchange)
    for _ in range(2):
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
    assert "refresh-1" not in listed.text
    async with application.state.session_factory() as session:
        stored = await session.get(CustomerConnection, ("plant", "google"))
        assert decrypt_text(settings, stored.refresh_token) == "refresh-1"
        assert stored.refresh_token.count("gAAAA") <= 1
        jobs = list(
            (await session.execute(select(Job).where(Job.customer_id == "plant", Job.kind == "sync_knowledge"))).scalars()
        )
    assert any(job.payload.get("source") == "drive" for job in jobs)
