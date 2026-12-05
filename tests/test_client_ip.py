"""The address a rate limit counts, behind a proxy and without one."""

from __future__ import annotations

from types import SimpleNamespace

from starlette.requests import Request

from app.security.client_ip import client_ip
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
