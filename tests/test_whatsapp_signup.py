"""Connecting a WhatsApp Business app number through Meta's Embedded Signup. Fake Graph API and session info."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import urlparse

import pytest
from sqlalchemy import func, select

from app.channels import meta, whatsapp
from app.db.models import Conversation, Job, WhatsAppChat, WhatsAppNumber
from app.queue.jobs import CHAT_KINDS
from app.security.crypto import decrypt_text
from app.staff.sessions import SESSION_COOKIE
from app.worker import build_context, run_chat_job
from tests.fakes import FakeGemini, text_response
from tests.test_meta_platform import ADMIN, HOOK, ROOT, SECRET, _setup

BUSINESS_TOKEN = "SECRET-business-token"
WABA, PHONE, CUSTOMER = "300400500", "900800700", "972501234567"
SIGNUP = "/public/whatsapp-signup"
FINISH = "FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING"
LINK = "/staff/onboarding/acme_test/whatsapp-link"


@pytest.fixture
def graph(monkeypatch):
    calls: list[tuple[str, str, dict, str]] = []

    async def fake(token, method, path, payload=None):
        calls.append((method, path, payload or {}, token))
        if path.startswith(f"{WABA}/phone_numbers"):
            return {"data": [{"id": PHONE, "display_phone_number": "+972 50-000-0000", "is_on_biz_app": True}]}
        return {"success": True, "display_phone_number": "+972 50-000-0000"}

    async def token(params):
        calls.append(("OAUTH", params["code"], params, ""))
        return BUSINESS_TOKEN

    monkeypatch.setattr(whatsapp, "call", fake)
    monkeypatch.setattr(meta, "access_token", token)
    return calls


async def _ready(api):
    client, application = await _setup(api)
    application.state.settings.meta_wa_signup_config_id = "signup-config"
    return client, application


async def _link(client) -> str:
    made = await client.post(LINK, json={"widget_id": "w1"}, headers=ROOT)
    assert made.status_code == 200, made.text
    return urlparse(made.json()["url"]).path


def _session_info(path: str, **changes) -> dict:
    """What the link page posts after Meta's popup. For coexistence Meta may send only the account id."""
    return {"link": path.rsplit("/", 1)[-1], "code": "the-code", "event": FINISH, "waba_id": WABA, **changes}


async def _connect(api):
    client, application = await _ready(api)
    done = await client.post(SIGNUP, json=_session_info(await _link(client)))
    assert done.status_code == 200, done.text
    return client, application, done.json()


async def _row(application) -> WhatsAppNumber | None:
    async with application.state.session_factory() as session:
        return await session.scalar(select(WhatsAppNumber))


async def _event(client, value: dict, field: str = "messages", secret: str = SECRET):
    body = {"object": "whatsapp_business_account", "entry": [{"id": WABA, "changes": [{"field": field, "value": value}]}]}
    raw = json.dumps(body).encode()
    signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return await client.post(HOOK, content=raw, headers={"X-Hub-Signature-256": signature, "Content-Type": "application/json"})


def _value(message_id: str, key: str = "messages", **extra) -> dict:
    message = {"from": CUSTOMER, "id": message_id, "timestamp": str(int(time.time())), "type": "text", "text": {"body": "hi"}}
    return {"metadata": {"phone_number_id": PHONE}, key: [message], **extra}


async def _count(application, model, *where) -> int:
    async with application.state.session_factory() as session:
        return await session.scalar(select(func.count()).select_from(model).where(*where))


async def _jobs(application) -> int:
    return await _count(application, Job, Job.kind.in_(CHAT_KINDS))


async def _drain(application, *replies):
    ctx = build_context(application.state.settings)
    ctx.gemini = FakeGemini(list(replies))
    while await run_chat_job(application.state.session_factory, ctx):
        pass
    return ctx


async def test_link_page_starts_coexistence_signup_signed_out_of_platform_admin(api, graph):
    client, application = await _ready(api)
    path = await _link(client)
    page = await client.get(path)
    assert page.status_code == 200 and page.headers["referrer-policy"] == "origin"
    for part in ("connect.facebook.net/en_US/sdk.js", '"config_id": "signup-config"', "whatsapp_business_app_onboarding",
                 'sessionInfoVersion: "3"', "override_default_response_type: true", "WA_EMBEDDED_SIGNUP"):
        assert part in page.text
    assert SECRET not in page.text
    assert (await client.get(path, headers={"accept-language": "he"})).text.count("חיבור וואטסאפ") == 1
    assert (await client.get(f"{path}/go")).status_code == 410

    client.cookies.set(SESSION_COOKIE, ROOT["X-Staff-Session"])
    assert (await client.get(path)).status_code == 403
    assert (await client.post(SIGNUP, json=_session_info(path))).status_code == 403
    client.cookies.clear()
    assert not graph and await _row(application) is None


async def test_signup_stores_the_connection_and_never_registers(api, graph):
    client, application, done = await _connect(api)
    row = await _row(application)
    assert (row.waba_id, row.phone_number_id, row.coexistence, row.answers) == (WABA, PHONE, True, False)
    assert row.token_enc != BUSINESS_TOKEN and decrypt_text(application.state.settings, row.token_enc) == BUSINESS_TOKEN
    assert (row.app_secret_enc, row.display_number) == ("", "+972 50-000-0000")
    assert done["display_number"] == "+972 50-000-0000"
    exchange = graph[0][2]
    assert (graph[0][0], exchange["client_id"], exchange["client_secret"], exchange["code"]) == ("OAUTH", "app-1", SECRET, "the-code")
    assert ("POST", f"{WABA}/subscribed_apps", {}, BUSINESS_TOKEN) in graph
    assert not [path for _method, path, _payload, _token in graph if "register" in path]

    shown = await client.get("/whatsapp/acme_test", headers=ADMIN)
    assert (shown.json()["coexistence"], shown.json()["answers"], shown.json()["removed"]) == (True, False, False)
    assert BUSINESS_TOKEN not in shown.text
    assert (await client.get(LINK, headers=ROOT)).json()["url"] == ""  # one connection per link
    manual = {"phone_number_id": PHONE, "waba_id": WABA, "widget_id": "w1", "token": "t", "platform": True}
    assert (await client.put("/whatsapp/acme_test", json=manual, headers=ADMIN)).status_code == 409


async def test_other_signups_and_bad_links_are_refused(api, graph):
    client, application = await _ready(api)
    path = await _link(client)
    assert (await client.post(SIGNUP, json=_session_info(path, event="FINISH"))).status_code == 400  # would need register
    assert (await client.post(SIGNUP, json=_session_info(path, link="nonsense"))).status_code == 410
    assert (await client.post(SIGNUP, json=_session_info(path, phone_number_id="111222333"))).status_code == 400
    assert await _row(application) is None
    assert not [call for call in graph if call[0] == "POST"]
    application.state.settings.meta_wa_signup_config_id = ""
    assert (await client.post(LINK, json={"widget_id": "w1"}, headers=ROOT)).status_code == 400
    assert (await client.get("/whatsapp/acme_test", headers=ADMIN)).json()["signup_available"] is False


async def test_nothing_answers_until_switched_on_then_replies_use_the_business_token(api, graph):
    client, application, _done = await _connect(api)
    graph.clear()
    assert (await _event(client, _value("wamid.1"))).status_code == 200
    assert await _jobs(application) == 0 and not graph

    on = await client.put("/whatsapp/acme_test/answers", json={"answers": True}, headers=ADMIN)
    assert on.status_code == 200 and on.json()["answers"] is True
    rules = {**on.json()["rules"], "delay_minutes": 0}
    assert (await client.put("/whatsapp/acme_test/rules", json=rules, headers=ADMIN)).status_code == 200
    await _event(client, _value("wamid.2"))
    assert await _jobs(application) == 1
    await _drain(application, text_response("We sell chairs"))
    sent = [(path, payload["text"]["body"], token) for _m, path, payload, token in graph if payload.get("type") == "text"]
    assert sent == [(f"{PHONE}/messages", "We sell chairs", BUSINESS_TOKEN)]

    await _event(client, _value("wamid.3"))  # switched off while the message waits
    await client.put("/whatsapp/acme_test/answers", json={"answers": False}, headers=ADMIN)
    graph.clear()
    ctx = await _drain(application, text_response("no"))
    assert not graph and not ctx.gemini.calls


async def test_echoes_history_and_state_sync_are_signature_checked_and_never_answered(api, graph):
    client, application, _done = await _connect(api)
    await client.put("/whatsapp/acme_test/answers", json={"answers": True}, headers=ADMIN)
    graph.clear()
    events = (
        ("smb_message_echoes", _value("wamid.e", "message_echoes")),
        ("history", _value("wamid.h")),  # history media comes with a "messages" list
        ("smb_app_state_sync", {"metadata": {"phone_number_id": PHONE}, "state_sync": [{"type": "contact"}]}),
    )
    for field, value in events:
        assert (await _event(client, value, field, secret="wrong")).status_code == 401
        assert (await _event(client, value, field)).status_code == 200
    assert await _jobs(application) == 0 and not graph
    assert await _count(application, Conversation) == 0 and await _count(application, WhatsAppChat) == 0


async def test_removal_in_the_phone_app_and_disconnect(api, graph):
    client, application, done = await _connect(api)
    update = {"event": "PARTNER_REMOVED", "waba_info": {"waba_id": WABA}}
    assert (await _event(client, update, "account_update", secret="wrong")).status_code == 401
    assert (await _row(application)).removed is False
    assert (await _event(client, update, "account_update")).status_code == 200
    assert (await _row(application)).removed is True

    assert (await client.post(f"{SIGNUP}/disconnect", json={"ticket": "x"})).status_code == 410
    assert (await client.post(f"{SIGNUP}/disconnect", json={"ticket": done["ticket"]})).status_code == 200
    assert await _row(application) is None

    again = await client.post(SIGNUP, json=_session_info(await _link(client)))
    assert again.status_code == 200
    assert (await client.delete("/whatsapp/acme_test", headers=ADMIN)).status_code == 200
    assert await _row(application) is None
