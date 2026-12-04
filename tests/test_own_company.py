"""A platform admin's own companies, and the pending invites on the setup page."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

from app.db.models import User
from app.oauth.flow import GrantedLogin
from tests.test_connect_link import _consent, _connection, _linked
from tests.test_onboarding import URL, _created, _session

OWN = "boss@platform.example"


async def _admin_email(application, member: bool) -> None:
    async with application.state.session_factory() as session:
        (await session.get(User, "root")).email = OWN
        if member:
            session.add(User(id="mine", customer_id="noa-bakery", name="Boss", role="admin", email=OWN.title(), allowed_agents=[]))
        await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("member", [True, False])
async def test_the_admins_google_account_only_for_their_own_company(api, monkeypatch, member):
    client, application, root, path, _granted = await _linked(api, monkeypatch, email=OWN)
    await _admin_email(application, member)

    async def exchange(*_args):
        return GrantedLogin("refresh", "openid", OWN)

    monkeypatch.setattr("app.api.connections.exchange_code", exchange)
    assert (await client.get("/staff/sources", headers=root)).json()["google_direct"] is member
    for body, page in ((None, "/app/admin/sources"), ({"return_to": "setup"}, "/app/admin/setup")):
        started = await client.post("/staff/sources/google/connect", headers=root, json=body)
        assert started.status_code == (200 if member else 403)
        if member:
            state = parse_qs(urlparse(started.json()["url"]).query)["state"][0]
            back = await client.get("/connections/google/callback", params={"state": state, "code": "c"})
            assert back.headers["location"] == f"{page}?connected=google"
    # The connect link, opened in the admin's signed-in browser, follows the same rule.
    client.cookies.set("staff_session", root["X-Staff-Session"])
    assert (await client.get(path)).status_code == (200 if member else 403)
    state = await _consent(client, path) if member else None
    if member:
        done = await client.get("/connections/google/callback", params={"state": state, "code": "c"})
        assert done.status_code == 200
    stored = await _connection(application, "noa-bakery")
    assert (stored.account_email == OWN) if member else stored is None


@pytest.mark.asyncio
async def test_pending_invites_stay_until_used_or_revoked(api):
    client, application = api
    root = await _created(client, application)
    links = {}
    for email in ("used@bakery.example", "gone@bakery.example", "waits@bakery.example"):
        sent = await client.post("/staff/users/invite", headers=root, json={"email": email, "role": "staff"})
        links[email] = sent.json()["link"]
    listed = (await client.get(f"{URL}/invites", headers=root)).json()
    assert {row["email"]: row["link"] for row in listed} == links  # the same links, after any reload
    token = lambda email: parse_qs(urlparse(links[email]).query)["token"][0]
    assert (await client.post("/auth/consume", json={"token": token("used@bakery.example")})).status_code == 200
    client.cookies.clear()
    gone = next(row["id"] for row in listed if row["email"] == "gone@bakery.example")
    dana = await _session(application, "dana", "admin", "noa-bakery")
    assert (await client.get(f"{URL}/invites", headers=dana)).status_code == 403
    assert (await client.delete(f"{URL}/invites/{gone}", headers=dana)).status_code == 403
    assert (await client.delete(f"/staff/onboarding/other/invites/{gone}", headers=root)).status_code == 404
    assert (await client.delete(f"{URL}/invites/{gone}", headers=root)).status_code == 200
    assert (await client.post("/auth/consume", json={"token": token("gone@bakery.example")})).status_code == 401
    left = (await client.get(f"{URL}/invites", headers=root)).json()
    assert [row["email"] for row in left] == ["waits@bakery.example"]
    again = await client.post("/staff/users/invite", headers=root, json={"email": "gone@bakery.example", "role": "staff"})
    assert again.status_code == 200
