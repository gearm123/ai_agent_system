"""A company's WhatsApp number, against a fake Meta API."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import time
import zipfile
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.channels import whatsapp
from app.channels.adapters import send_whatsapp
from app.companies import load_company, overlay
from app.core.handoff import visitor_label
from app.core.monitoring import company_monitoring
from app.core.runner import VISITOR_BLOCKED_TOOLS
from app.db.models import Conversation, Job, Message, User, WhatsAppChat, WhatsAppNumber, Widget, utcnow
from app.db.repositories import save_customer, sync_agents
from app.queue.jobs import CHAT_KINDS
from app.staff.sessions import open_staff_session
from app.worker import build_context, run_chat_job
from tests.fakes import FakeGemini, text_response

TOKEN = "EAAG-SECRET-access-token"
APP_SECRET = "SECRET-app-secret"
ADMIN = {"X-API-Key": "test-key"}
AGENT = "office-assistant"
PHONE_ID = "1098765432"
CUSTOMER = "972501234567"


@pytest.fixture
def meta(monkeypatch):
    calls: list[tuple[str, str, dict, str]] = []

    async def fake(token, method, path, payload=None):
        calls.append((method, path, payload or {}, token))
        return {"display_phone_number": "+972 3 000 0000"} if method == "GET" else {"success": True}

    monkeypatch.setattr(whatsapp, "call", fake)
    return calls


def _sent(calls) -> list[str]:
    return [payload["text"]["body"] for _m, _p, payload, _t in calls if payload.get("type") == "text"]


async def _connected(api, *replies):
    client, application = api
    factory = application.state.session_factory
    async with factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=[AGENT], sources=[])
        session.add(User(id="dana", customer_id="acme_test", name="Dana", role="admin", allowed_agents=[]))
        session.add(Widget(id="w1", company_id="acme_test", public_key="pk1", agent_name=AGENT))
        await session.commit()
    body = {"phone_number_id": PHONE_ID, "waba_id": "2000000001", "widget_id": "w1", "token": TOKEN, "app_secret": APP_SECRET}
    saved = await client.put("/whatsapp/acme_test", json=body, headers=ADMIN)
    assert saved.status_code == 200, saved.text
    ctx = build_context(application.state.settings)
    ctx.gemini = FakeGemini(list(replies))
    path = "/public/whatsapp/" + saved.json()["webhook_url"].rsplit("/", 1)[-1]
    return client, factory, ctx, path, saved


async def _post(client, path, message_id: str, text: str | None = "hi", secret: str = APP_SECRET, phone_id: str = PHONE_ID):
    message = {"from": CUSTOMER, "id": message_id, "timestamp": str(int(time.time())), "type": "text", "text": {"body": text}}
    if text is None:
        message = {**message, "type": "image", "image": {"id": "m1"}}
        del message["text"]
    value = {"metadata": {"phone_number_id": phone_id}, "contacts": [{"wa_id": CUSTOMER, "profile": {"name": "Noa"}}], "messages": [message]}
    raw = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": value}]}]}).encode()
    signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return await client.post(path, content=raw, headers={"X-Hub-Signature-256": signature, "Content-Type": "application/json"})


async def _drain(factory, ctx) -> None:
    while await run_chat_job(factory, ctx):
        pass


async def _count(factory, model, *where) -> int:
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(model).where(*where))


async def test_secrets_are_never_returned_or_exported(api, meta):
    client, factory, _ctx, _path, saved = await _connected(api)
    shown = await client.get("/whatsapp/acme_test", headers=ADMIN)
    assert shown.json() == saved.json() and shown.json()["verify_token"]
    for text in (saved.text, shown.text):
        assert TOKEN not in text and APP_SECRET not in text
    assert ("POST", "2000000001/subscribed_apps", {}, TOKEN) in meta
    tested = await client.post("/whatsapp/acme_test/test", headers=ADMIN)
    assert tested.json() == {"ok": True, "display_number": "+972 3 000 0000"}
    kept = await client.put("/whatsapp/acme_test", json={"phone_number_id": PHONE_ID, "waba_id": "2000000001", "widget_id": "w1"}, headers=ADMIN)
    assert kept.json() == shown.json()  # empty secrets keep the stored ones; the webhook stays the same
    async with factory() as session:
        row = await session.scalar(select(WhatsAppNumber))
        assert TOKEN not in row.token_enc and APP_SECRET not in row.app_secret_enc
        from app.core.company_data import delete_company, export_company

        with zipfile.ZipFile(io.BytesIO(await export_company(session, "acme_test"))) as archive:
            exported = "".join(archive.read(name).decode() for name in archive.namelist())
        assert PHONE_ID in exported
        for secret in (TOKEN, APP_SECRET, row.token_enc, row.app_secret_enc, shown.json()["verify_token"]):
            assert secret not in exported
        await delete_company(session, "acme_test")
    assert await _count(factory, WhatsAppNumber) == 0


async def test_handshake_signature_and_dedupe(api, meta):
    client, factory, _ctx, path, saved = await _connected(api)
    asked = {"hub.mode": "subscribe", "hub.challenge": "12345", "hub.verify_token": saved.json()["verify_token"]}
    answered = await client.get(path, params=asked)
    assert (answered.status_code, answered.text) == (200, "12345")
    assert (await client.get(path, params={**asked, "hub.verify_token": "wrong"})).status_code == 403
    assert (await client.get("/public/whatsapp/nothing", params=asked)).status_code == 403

    assert (await _post(client, path, "wamid.1", secret="wrong")).status_code == 401
    assert (await client.post(path, content=b"{}")).status_code == 401
    assert (await _post(client, path, "wamid.1", phone_id="999999")).status_code == 200  # another number
    assert await _count(factory, Job, Job.kind.in_(CHAT_KINDS)) == 0
    for _ in range(2):
        assert (await _post(client, path, "wamid.2")).status_code == 200
    assert await _count(factory, Job, Job.kind.in_(CHAT_KINDS)) == 1


async def test_visitor_run_split_reply_read_receipt_and_non_text(api, meta):
    long = "word " * 1500
    client, factory, ctx, path, _saved = await _connected(api, text_response(long))
    await _post(client, path, "wamid.1", None)
    await _drain(factory, ctx)
    assert _sent(meta) == ["I can only read text messages for now"]
    assert await _count(factory, Conversation) == 0 and not ctx.gemini.calls

    await _post(client, path, "wamid.2", "What do you sell?")
    await _drain(factory, ctx)
    sent = _sent(meta)[1:]
    assert len(sent) == 2 and all(len(part) <= 4000 for part in sent)
    assert " ".join(sent).split() == long.split()
    read = {"messaging_product": "whatsapp", "status": "read", "message_id": "wamid.2"}
    assert ("POST", f"{PHONE_ID}/messages", read, TOKEN) in meta
    offered = {spec.name for spec in ctx.gemini.calls[0]["declarations"]}
    assert offered and not offered & VISITOR_BLOCKED_TOOLS
    async with factory() as session:
        conversation = await session.scalar(select(Conversation))
        assert (conversation.channel, conversation.channel_address, conversation.user_id) == ("whatsapp", CUSTOMER, None)
        assert visitor_label(conversation) == "WhatsApp user"
        assert (await company_monitoring(session))["acme_test"]["whatsapp"] == 1


async def test_staff_reply_inside_and_outside_the_24_hour_window(api, meta):
    client, factory, ctx, path, _saved = await _connected(api)
    await _post(client, path, "wamid.1", "I want to talk to a human")
    await _drain(factory, ctx)
    async with factory() as session:
        conversation = await session.scalar(select(Conversation))
        assert conversation.handled_by == "human"
        staff = {"X-Staff-Session": await open_staff_session(session, user_id="dana", customer_id="acme_test", platform_admin=False)}
    url = f"/conversations/{conversation.id}/reply"
    assert (await client.post(url, json={"text": "Dana here"}, headers=staff)).status_code == 200
    await _drain(factory, ctx)
    assert _sent(meta)[-1] == "Dana here"

    async with factory() as session:
        chat = await session.scalar(select(WhatsAppChat))
        chat.last_inbound_at = utcnow() - timedelta(hours=25)
        await session.commit()
    before = await _count(factory, Message)
    refused = await client.post(url, json={"text": "Still there?"}, headers=staff)
    assert (refused.status_code, refused.json()["detail"]) == (409, "WhatsApp only allows template messages after 24 hours")
    assert await _count(factory, Message) == before and _sent(meta)[-1] == "Dana here"

    await _post(client, path, "wamid.2", "Yes")  # the customer writes again, so the window reopens at once
    assert (await client.post(url, json={"text": "Good"}, headers=staff)).status_code == 200


async def test_notifications_use_the_company_number_then_the_server_one(api, meta):
    _client, factory, ctx, _path, _saved = await _connected(api)
    server = ctx.settings.model_copy(update={"whatsapp_token": "server-token", "whatsapp_phone_id": "555"})
    async with factory() as session:
        await send_whatsapp(overlay(server, await load_company(session, server, "acme_test")), "15550001111", "own")
    await send_whatsapp(server, "15550001111", "fallback")
    assert [(path, token) for _m, path, _p, token in meta[-2:]] == [(f"{PHONE_ID}/messages", TOKEN), ("555/messages", "server-token")]


async def test_setup_purpose_and_disconnect(api, meta):
    client, factory, _ctx, path, _saved = await _connected(api)
    async with factory() as session:
        session.add(User(id="root", customer_id=None, name="Root", role="platform_admin", allowed_agents=[]))
        await session.commit()
        root = {"X-Staff-Session": await open_staff_session(session, user_id="root", customer_id="acme_test", platform_admin=True)}
    url = "/staff/onboarding/acme_test"
    assert "whatsapp" in (await client.get(url, headers=root)).json()["purposes"]
    assert (await client.put(f"{url}/purposes", json={"purposes": []}, headers=root)).status_code == 400
    assert (await client.delete("/whatsapp/acme_test", headers=ADMIN)).json() == {"deleted": True}
    assert (await _post(client, path, "wamid.1")).status_code == 401
    chosen = await client.put(f"{url}/purposes", json={"purposes": ["whatsapp"]}, headers=root)
    assert chosen.json()["purposes"] == ["whatsapp"]
