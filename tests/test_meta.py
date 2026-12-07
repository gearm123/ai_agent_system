"""A company's Facebook Page and Instagram account, against a fake Meta API."""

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

from app.channels import meta
from app.channels.text import split_message
from app.core.handoff import visitor_label
from app.core.monitoring import company_monitoring
from app.core.runner import VISITOR_BLOCKED_TOOLS
from app.db.models import Conversation, Job, Message, MetaChat, MetaPage, User, Widget, utcnow
from app.db.repositories import save_customer, sync_agents
from app.queue.jobs import CHAT_KINDS
from app.staff.sessions import open_staff_session
from app.worker import build_context, run_chat_job
from tests.fakes import FakeGemini, text_response

TOKEN = "EAAB-SECRET-page-token"
APP_SECRET = "SECRET-app-secret"
ADMIN = {"X-API-Key": "test-key"}
AGENT = "office-assistant"
PAGE, INSTAGRAM, PERSON = "100200300", "17841400000", "555000111"


@pytest.fixture
def graph(monkeypatch):
    calls: list[tuple[str, str, dict, str]] = []

    async def fake(token, method, path, payload=None):
        calls.append((method, path, payload or {}, token))
        return {"name": "Acme Page", "instagram_business_account": {"id": INSTAGRAM}} if method == "GET" else {"success": True}

    monkeypatch.setattr(meta, "call", fake)
    return calls


def _sent(calls) -> list[dict]:
    return [payload for _m, path, payload, _t in calls if path == f"{PAGE}/messages"]


async def _connected(api, *replies):
    client, application = api
    factory = application.state.session_factory
    async with factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=[AGENT], sources=[])
        session.add(User(id="dana", customer_id="acme_test", name="Dana", role="admin", allowed_agents=[]))
        session.add(Widget(id="w1", company_id="acme_test", public_key="pk1", agent_name=AGENT))
        await session.commit()
    body = {"page_id": PAGE, "instagram_id": INSTAGRAM, "widget_id": "w1", "token": TOKEN, "app_secret": APP_SECRET}
    saved = await client.put("/meta/acme_test", json=body, headers=ADMIN)
    assert saved.status_code == 200, saved.text
    ctx = build_context(application.state.settings)
    ctx.gemini = FakeGemini(list(replies))
    path = "/public/meta/" + saved.json()["webhook_url"].rsplit("/", 1)[-1]
    return client, factory, ctx, path, saved


async def _post(client, path, mid: str, text: str | None = "hi", *, kind: str = "page", secret: str = APP_SECRET, **extra):
    ours = PAGE if kind == "page" else INSTAGRAM
    message = {"mid": mid, **({"text": text} if text is not None else {"attachments": [{"type": "image"}]}), **extra}
    event = {"sender": {"id": PERSON}, "recipient": {"id": ours}, "timestamp": int(time.time() * 1000), "message": message}
    raw = json.dumps({"object": kind, "entry": [{"id": ours, "messaging": [event]}]}).encode()
    signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return await client.post(path, content=raw, headers={"X-Hub-Signature-256": signature})


async def _drain(factory, ctx) -> None:
    while await run_chat_job(factory, ctx):
        pass


async def _count(factory, model, *where) -> int:
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(model).where(*where))


async def test_secrets_are_never_returned_or_exported(api, graph):
    client, factory, _ctx, _path, saved = await _connected(api)
    shown = await client.get("/meta/acme_test", headers=ADMIN)
    assert shown.json() == saved.json() and shown.json()["page_name"] == "Acme Page"
    assert TOKEN not in saved.text + shown.text and APP_SECRET not in saved.text + shown.text
    assert (await client.post("/meta/acme_test/test", headers=ADMIN)).json() == {"ok": True, "page_name": "Acme Page"}
    wrong = {"page_id": PAGE, "instagram_id": "999999999", "widget_id": "w1"}
    assert (await client.put("/meta/acme_test", json=wrong, headers=ADMIN)).status_code == 400
    async with factory() as session:
        row = await session.scalar(select(MetaPage))
        from app.core.company_data import delete_company, export_company

        with zipfile.ZipFile(io.BytesIO(await export_company(session, "acme_test"))) as archive:
            exported = "".join(archive.read(name).decode() for name in archive.namelist())
        assert PAGE in exported
        for secret in (TOKEN, APP_SECRET, row.token_enc, row.app_secret_enc, shown.json()["verify_token"]):
            assert secret not in exported
        await delete_company(session, "acme_test")
    assert await _count(factory, MetaPage) == 0


async def test_handshake_signature_echo_and_dedupe(api, graph):
    client, factory, _ctx, path, saved = await _connected(api)
    asked = {"hub.mode": "subscribe", "hub.challenge": "42", "hub.verify_token": saved.json()["verify_token"]}
    answered = await client.get(path, params=asked)
    assert (answered.status_code, answered.text) == (200, "42")
    assert (await client.get(path, params={**asked, "hub.verify_token": "wrong"})).status_code == 403

    assert (await _post(client, path, "m1", secret="wrong")).status_code == 401
    assert (await _post(client, path, "m2", is_echo=True)).status_code == 200
    assert (await _post(client, path, "m3", kind="instagram", is_echo=True)).status_code == 200
    assert await _count(factory, Job, Job.kind.in_(CHAT_KINDS)) == 0
    for _ in range(2):
        assert (await _post(client, path, "m4")).status_code == 200
    assert await _count(factory, Job, Job.kind.in_(CHAT_KINDS)) == 1


async def test_messenger_and_instagram_replies(api, graph):
    long = "שלום " * 400  # 2,000 characters, 3,600 bytes
    client, factory, ctx, path, _saved = await _connected(api, text_response(long), text_response(long))
    await _post(client, path, "m0", None)
    await _drain(factory, ctx)
    assert _sent(graph)[0]["message"]["text"] == "I can only read text messages for now" and not ctx.gemini.calls

    await _post(client, path, "m1", "Hello")
    await _drain(factory, ctx)
    messenger = _sent(graph)[1:]
    assert all(part["messaging_type"] == "RESPONSE" and part["recipient"] == {"id": PERSON} for part in messenger)
    assert all(len(part["message"]["text"]) <= 2000 for part in messenger)

    await _post(client, path, "m2", "Hello", kind="instagram")
    await _drain(factory, ctx)
    instagram = _sent(graph)[1 + len(messenger):]
    assert len(instagram) >= 4 and all(len(part["message"]["text"].encode()) <= 1000 for part in instagram)
    assert " ".join(part["message"]["text"] for part in instagram).split() == long.split()
    offered = {spec.name for spec in ctx.gemini.calls[0]["declarations"]}
    assert offered and not offered & VISITOR_BLOCKED_TOOLS
    async with factory() as session:
        rows = (await session.scalars(select(Conversation))).all()
        assert {(row.channel, row.channel_address, row.user_id) for row in rows} == {
            ("messenger", PERSON, None), ("instagram", PERSON, None)}
        assert {visitor_label(row) for row in rows} == {"Messenger user", "Instagram user"}
        seen = (await company_monitoring(session))["acme_test"]
        assert (seen["messenger"], seen["instagram"]) == (1, 1)


@pytest.mark.parametrize("kind, channel, label", [("page", "messenger", "Messenger"), ("instagram", "instagram", "Instagram")])
async def test_staff_reply_is_blocked_after_24_hours(api, graph, kind, channel, label):
    client, factory, ctx, path, _saved = await _connected(api)
    await _post(client, path, "m1", "I want to talk to a human", kind=kind)
    await _drain(factory, ctx)
    async with factory() as session:
        conversation = await session.scalar(select(Conversation).where(Conversation.channel == channel))
        assert conversation.handled_by == "human"
        staff = {"X-Staff-Session": await open_staff_session(session, user_id="dana", customer_id="acme_test", platform_admin=False)}
    url = f"/conversations/{conversation.id}/reply"
    assert (await client.post(url, json={"text": "Dana here"}, headers=staff)).status_code == 200
    await _drain(factory, ctx)
    assert _sent(graph)[-1]["message"]["text"] == "Dana here"
    async with factory() as session:
        chat = await session.scalar(select(MetaChat))
        chat.last_inbound_at = utcnow() - timedelta(hours=25)
        await session.commit()
    before = await _count(factory, Message)
    refused = await client.post(url, json={"text": "Still there?"}, headers=staff)
    assert refused.status_code == 409 and refused.json()["detail"].startswith(f"{label} only allows replies within 24 hours")
    assert await _count(factory, Message) == before


def test_parts_fit_a_byte_limit_even_without_spaces():
    parts = split_message("א" * 1200, 1000, in_bytes=True)
    assert [len(part) for part in parts] == [500, 500, 200]
