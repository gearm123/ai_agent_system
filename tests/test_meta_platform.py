"""The platform's own Meta app: one webhook for every company, and connecting a Page through a link. Fake Meta API."""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import re
import time
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import select

from app.channels import meta, whatsapp
from app.db.models import CustomerConfig, Job, MetaPage, Widget, WhatsAppNumber
from app.db.repositories import save_customer, sync_agents
from app.queue.jobs import CHAT_KINDS
from app.security.crypto import decrypt_text
from tests.test_onboarding import _session

ADMIN = {"X-API-Key": "test-key"}
AGENT = "office-assistant"
PAGE, INSTAGRAM, PHONE, PERSON = "100200300", "17841400000", "900800700", "555000111"
SECRET, VERIFY = "platform-app-secret", "platform-verify"
USER_TOKEN, PAGE_TOKEN = "SECRET-long-lived-user", "SECRET-page-token"
HOOK = "/public/meta-app"
ROOT: dict = {}  # the platform admin's session, who makes the links


@pytest.fixture
def graph(monkeypatch):
    calls: list[tuple[str, str, str]] = []

    async def fake(token, method, path, payload=None):
        calls.append((method, path, token))
        if path.startswith("me/accounts"):
            return {"data": [
                {"id": PAGE, "name": "Acme <Page>", "access_token": PAGE_TOKEN, "instagram_business_account": {"id": INSTAGRAM}},
                {"id": "444555666", "name": "Second", "access_token": "second-token"},
            ]}
        return {"success": True, "display_phone_number": "+972 50", "name": "Own Page",
                "instagram_business_account": {"id": "17849999999"}}

    async def token(params):
        calls.append(("OAUTH", params.get("grant_type") or "code", params["client_secret"]))
        return USER_TOKEN if params.get("grant_type") else "short-lived"

    monkeypatch.setattr(meta, "call", fake)
    monkeypatch.setattr(meta, "access_token", token)
    monkeypatch.setattr(whatsapp, "call", fake)
    return calls


async def _setup(api):
    client, application = api
    settings = application.state.settings
    settings.meta_app_id, settings.meta_app_secret, settings.meta_webhook_verify_token = "app-1", SECRET, VERIFY
    async with application.state.session_factory() as session:
        await sync_agents(session)
        for company, widget in (("acme_test", "w1"), ("other_test", "w2")):
            await save_customer(session, customer_id=company, name=company, agents=[AGENT], sources=[])
            if await session.get(CustomerConfig, company) is None:
                session.add(CustomerConfig(customer_id=company))
            session.add(Widget(id=widget, company_id=company, public_key=f"pk-{widget}", agent_name=AGENT))
        await session.commit()
    ROOT.update(await _session(application, "root", "platform_admin", None))
    return client, application


async def _link(client, company: str = "acme_test", widget: str = "w1") -> str:
    made = await client.post(f"/staff/onboarding/{company}/facebook-link", json={"widget_id": widget}, headers=ROOT)
    assert made.status_code == 200, made.text
    return urlparse(made.json()["url"]).path


async def _sign_in(client, path: str):
    """Through the consent screen and back, to the Page choice."""
    sent = await client.get(f"{path}/go")
    assert sent.status_code == 302, sent.text
    where = urlparse(sent.headers["location"])
    query = parse_qs(where.query)
    assert where.netloc == "www.facebook.com"
    assert query["redirect_uri"] == ["http://127.0.0.1:8000/connections/facebook/callback"]
    assert {"pages_messaging", "pages_manage_metadata", "instagram_basic", "instagram_manage_messages"} <= set(
        query["scope"][0].split(","))
    return await client.get("/connections/facebook/callback", params={"state": query["state"][0], "code": "c"})


def _ticket(picker) -> str:
    return html.unescape(re.search(r'name="ticket" value="([^"]+)"', picker.text).group(1))


async def _connected(api):
    client, application = await _setup(api)
    picker = await _sign_in(client, await _link(client))
    done = await client.post("/public/facebook-page", data={"ticket": _ticket(picker), "page_id": PAGE})
    assert done.status_code == 200, done.text
    return client, application


async def _number(client):
    body = {"phone_number_id": PHONE, "waba_id": "112233445", "widget_id": "w2", "token": "wa-token", "platform": True}
    saved = await client.put("/whatsapp/other_test", json=body, headers=ADMIN)
    assert saved.status_code == 200, saved.text
    return saved.json()


def _message(kind: str, receiver: str, mid: str) -> dict:
    if kind == "whatsapp_business_account":
        message = {"id": mid, "from": PERSON, "type": "text", "text": {"body": "hi"}, "timestamp": str(int(time.time()))}
        value = {"metadata": {"phone_number_id": receiver}, "messages": [message]}
        return {"object": kind, "entry": [{"id": "112233445", "changes": [{"field": "messages", "value": value}]}]}
    event = {"sender": {"id": PERSON}, "timestamp": int(time.time() * 1000), "message": {"mid": mid, "text": "hi"}}
    return {"object": kind, "entry": [{"id": receiver, "messaging": [event]}]}


async def _post(client, body, *, secret: str = SECRET, path: str = HOOK):
    raw = json.dumps(body).encode()
    signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return await client.post(path, content=raw, headers={"X-Hub-Signature-256": signature})


async def _jobs(application) -> list[Job]:
    async with application.state.session_factory() as session:
        return list((await session.scalars(select(Job).where(Job.kind.in_(CHAT_KINDS)))).all())


async def test_the_central_webhook_checks_the_platform_secret(api, graph):
    client, application = await _connected(api)
    asked = {"hub.mode": "subscribe", "hub.challenge": "42", "hub.verify_token": VERIFY}
    answered = await client.get(HOOK, params=asked)
    assert (answered.status_code, answered.text) == (200, "42")
    assert (await client.get(HOOK, params={**asked, "hub.verify_token": "wrong"})).status_code == 403
    assert (await _post(client, _message("page", PAGE, "m1"), secret="wrong")).status_code == 401
    assert (await client.post(HOOK, content=b"{}")).status_code == 401
    application.state.settings.meta_app_secret = application.state.settings.meta_webhook_verify_token = ""
    assert (await _post(client, _message("page", PAGE, "m1"), secret="")).status_code == 401
    assert (await client.get(HOOK, params={**asked, "hub.verify_token": ""})).status_code == 403
    assert not await _jobs(application)


async def test_events_are_routed_by_the_receiving_id(api, graph, caplog):
    client, application = await _connected(api)
    await _number(client)
    for mid, kind, receiver in (("m1", "page", PAGE), ("m2", "instagram", INSTAGRAM), ("m3", "whatsapp_business_account", PHONE)):
        assert (await _post(client, _message(kind, receiver, mid))).status_code == 200
    jobs = await _jobs(application)
    assert sorted((job.customer_id, job.payload["channel"]) for job in jobs) == [
        ("acme_test", "instagram"), ("acme_test", "messenger"), ("other_test", "whatsapp")]

    caplog.set_level("INFO", logger="app.api.meta_app")
    for kind in ("page", "instagram", "whatsapp_business_account"):
        assert (await _post(client, _message(kind, "999999999", f"x-{kind}"))).status_code == 200
        assert f"Ignored a Meta {kind} event for 999999999" in caplog.text
    for odd in ({"object": "user", "entry": []}, {"entry": 1}, [], {"object": "page", "entry": [None, {}]}):
        assert (await _post(client, odd)).status_code == 200
    assert len(await _jobs(application)) == 3


async def test_the_connect_link_stores_the_chosen_page(api, graph):
    client, application = await _setup(api)
    path = await _link(client)
    shown = await client.get(path)
    assert shown.status_code == 200 and "Connect with Facebook" in shown.text
    picker = await _sign_in(client, path)
    assert picker.status_code == 200 and "Acme &lt;Page&gt;" in picker.text and "Second" in picker.text
    assert USER_TOKEN not in picker.text and PAGE_TOKEN not in picker.text
    assert [call[1] for call in graph if call[0] == "OAUTH"] == ["code", "fb_exchange_token"]

    ticket = _ticket(picker)
    forged = json.dumps([path.rsplit("/", 1)[1], "stolen", int(time.time()) + 600])
    assert (await client.post("/public/facebook-page", data={"ticket": forged, "page_id": PAGE})).status_code == 410
    done = await client.post("/public/facebook-page", data={"ticket": ticket, "page_id": PAGE})
    assert done.status_code == 200 and "Connected, thank you" in done.text
    assert ("POST", f"{PAGE}/subscribed_apps?subscribed_fields=messages", PAGE_TOKEN) in graph
    async with application.state.session_factory() as session:
        row = await session.scalar(select(MetaPage))
        assert (row.company_id, row.widget_id, row.page_id, row.instagram_id) == ("acme_test", "w1", PAGE, INSTAGRAM)
        assert row.token_enc != PAGE_TOKEN and decrypt_text(application.state.settings, row.token_enc) == PAGE_TOKEN
        assert (row.app_secret_enc, row.verify_token_enc) == ("", "")
    # one connection per link
    assert (await client.get(path)).status_code == 410
    assert (await client.post("/public/facebook-page", data={"ticket": ticket, "page_id": PAGE})).status_code == 410
    state = (await client.get("/meta/acme_test", headers=ADMIN)).json()
    assert state["configured"] and state["platform"] and state["page_name"] == "Acme <Page>"
    assert "webhook_url" not in state and PAGE_TOKEN not in json.dumps(state)
    # the company's own app cannot take over until this is disconnected
    own = {"page_id": PAGE, "widget_id": "w1", "app_secret": "s"}
    assert (await client.put("/meta/acme_test", json=own, headers=ADMIN)).status_code == 409
    again = await client.post("/staff/onboarding/acme_test/facebook-link", json={"widget_id": "w1"}, headers=ROOT)
    assert again.status_code == 409

    # the same Page is not given to a second company
    picker = await _sign_in(client, await _link(client, "other_test", "w2"))
    taken = await client.post("/public/facebook-page", data={"ticket": _ticket(picker), "page_id": PAGE})
    assert taken.status_code == 409

    assert (await client.delete("/meta/acme_test", headers=ADMIN)).status_code == 200
    assert ("DELETE", f"{PAGE}/subscribed_apps", PAGE_TOKEN) in graph
    assert (await _post(client, _message("page", PAGE, "late"))).status_code == 200
    assert not await _jobs(application)


async def _consent_query(client) -> dict:
    sent = await client.get(f"{await _link(client)}/go")
    return parse_qs(urlparse(sent.headers["location"]).query)


async def test_the_consent_screen_asks_for_scopes_without_a_login_configuration(api, graph):
    client, _application = await _setup(api)
    query = await _consent_query(client)
    assert "pages_messaging" in query["scope"][0] and "config_id" not in query


async def test_a_login_configuration_replaces_the_scopes(api, graph):
    client, application = await _setup(api)
    application.state.settings.meta_login_config_id = "778899"
    query = await _consent_query(client)
    assert query["config_id"] == ["778899"] and "scope" not in query
    assert query["response_type"] == ["code"] and query["state"]


async def test_a_link_needs_the_platform_app_and_a_current_signature(api, graph):
    client, application = await _setup(api)
    path = await _link(client)
    assert (await client.get("/connections/facebook/callback", params={"state": "bad.state", "code": "c"})).status_code == 410
    sent = await client.get(f"{path}/go")
    state = parse_qs(urlparse(sent.headers["location"]).query)["state"][0]
    declined = await client.get("/connections/facebook/callback", params={"state": state, "error": "access_denied"})
    assert declined.status_code == 400
    assert (await client.delete("/staff/onboarding/acme_test/facebook-link", headers=ROOT)).json()["url"] == ""
    assert (await client.get("/connections/facebook/callback", params={"state": state, "code": "c"})).status_code == 410
    application.state.settings.meta_app_secret = ""
    refused = await client.post("/staff/onboarding/acme_test/facebook-link", json={"widget_id": "w1"}, headers=ROOT)
    assert refused.status_code == 400
    number = {"phone_number_id": PHONE, "waba_id": "112233445", "widget_id": "w1", "token": "t", "platform": True}
    assert (await client.put("/whatsapp/acme_test", json=number, headers=ADMIN)).status_code == 400


async def test_own_app_connections_keep_their_own_webhook(api, graph):
    client, application = await _setup(api)
    page = {"page_id": PAGE, "widget_id": "w1", "token": "own-token", "app_secret": "own-secret"}
    saved = await client.put("/meta/acme_test", json=page, headers=ADMIN)
    assert saved.status_code == 200 and saved.json()["platform"] is False and saved.json()["verify_token"]
    path = "/public/meta/" + saved.json()["webhook_url"].rsplit("/", 1)[-1]
    # the platform webhook does not deliver to an own-app company, and the company's webhook still does
    assert (await _post(client, _message("page", PAGE, "m1"))).status_code == 200
    assert not await _jobs(application)
    assert (await _post(client, _message("page", PAGE, "m2"), secret=SECRET, path=path)).status_code == 401
    assert (await _post(client, _message("page", PAGE, "m3"), secret="own-secret", path=path)).status_code == 200
    assert len(await _jobs(application)) == 1

    # a WhatsApp number can move to the platform app and back; going back needs the secret again
    first = await _number(client)
    assert first["platform"] and "webhook_url" not in first
    body = {"phone_number_id": PHONE, "waba_id": "112233445", "widget_id": "w2"}
    assert (await client.put("/whatsapp/other_test", json=body, headers=ADMIN)).status_code == 400
    back = await client.put("/whatsapp/other_test", json={**body, "app_secret": "own-secret"}, headers=ADMIN)
    assert back.status_code == 200 and back.json()["platform"] is False and back.json()["verify_token"]
    own_path = "/public/whatsapp/" + back.json()["webhook_url"].rsplit("/", 1)[-1]
    event = _message("whatsapp_business_account", PHONE, "w1")
    assert (await _post(client, event, secret="own-secret", path=own_path)).status_code == 200
    assert len(await _jobs(application)) == 2
    async with application.state.session_factory() as session:
        assert (await session.scalar(select(WhatsAppNumber))).app_secret_enc
