"""The address a rate limit counts, behind a proxy and without one."""

from __future__ import annotations

from types import SimpleNamespace

from starlette.requests import Request

from app.db.models import User
from app.db.repositories import save_customer, sync_agents
from app.security.client_ip import client_ip
from app.staff.sessions import open_staff_session
from tests.conftest import make_settings


def _request(headers: list[tuple[str, str]], **settings) -> Request:
    app = SimpleNamespace(state=SimpleNamespace(settings=make_settings(**settings)))
    return Request({
        "type": "http", "app": app, "client": ("10.0.0.1", 1),
        "headers": [(name.lower().encode(), value.encode()) for name, value in headers],
    })


SPOOFED = [("X-Forwarded-For", "1.1.1.1, 203.0.113.9"), ("CF-Connecting-IP", "2.2.2.2")]


def test_without_a_proxy_headers_are_ignored():
    assert client_ip(_request(SPOOFED, render=False)) == "10.0.0.1"


def test_on_render_only_the_appended_hop_counts():
    assert client_ip(_request(SPOOFED, render=True)) == "203.0.113.9"
    split = [("X-Forwarded-For", "1.1.1.1"), ("X-Forwarded-For", "203.0.113.9")]
    assert client_ip(_request(split, render=True)) == "203.0.113.9"
    assert client_ip(_request([("X-Forwarded-For", "1.1.1.1, junk")], render=True)) == "10.0.0.1"
    assert client_ip(_request([], render=True)) == "10.0.0.1"


def test_a_configured_header_and_hop_count():
    assert client_ip(_request(SPOOFED, client_ip_header="cf-connecting-ip")) == "2.2.2.2"
    chain = [("X-Forwarded-For", "1.1.1.1, 203.0.113.9, 198.51.100.2")]
    assert client_ip(_request(chain, render=True, trusted_proxy_hops=2)) == "203.0.113.9"


async def test_a_changing_first_hop_does_not_dodge_the_sign_in_limit(api):
    client, application = api
    application.state.settings.render = True
    codes = []
    for number in range(40):
        sent = await client.post(
            "/auth/email", json={"email": f"p{number}@x.example"}, headers={"X-Forwarded-For": f"9.9.9.{number}, 203.0.113.9"}
        )
        codes.append(sent.status_code)
    assert codes[0] == 200 and codes[-1] == 429


async def test_the_debug_view_is_for_platform_admins_only(api):
    client, application = api
    application.state.settings.render = True
    async with application.state.session_factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=["admin-assistant"])
        session.add(User(id="root", customer_id=None, name="Root", role="platform_admin", allowed_agents=[]))
        session.add(User(id="boss", customer_id="acme_test", name="Boss", role="admin", allowed_agents=[]))
        await session.commit()
        root = await open_staff_session(session, user_id="root", customer_id="acme_test", platform_admin=True)
        boss = await open_staff_session(session, user_id="boss", customer_id="acme_test", platform_admin=False)
    for headers, code in (({}, 401), ({"X-Staff-Session": boss}, 403), ({"X-API-Key": "test-key"}, 403)):
        assert (await client.get("/admin/debug/client-ip", headers=headers)).status_code == code
    sent = {"X-Staff-Session": root, "X-Forwarded-For": "1.1.1.1, 203.0.113.9", "CF-Connecting-IP": "2.2.2.2"}
    assert (await client.get("/admin/debug/client-ip", headers=sent)).json() == {
        "client_ip": "203.0.113.9", "x_forwarded_for": "1.1.1.1, 203.0.113.9", "cf_connecting_ip": "2.2.2.2",
    }
