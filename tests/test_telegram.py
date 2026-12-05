"""A company's Telegram bot, against a fake Telegram API."""

from __future__ import annotations

import io
import zipfile

import pytest
from sqlalchemy import func, select

from app.channels import telegram
from app.core.monitoring import company_monitoring
from app.core.runner import VISITOR_BLOCKED_TOOLS
from app.db.models import Conversation, Job, Message, TelegramBot, TelegramChat, User, Widget
from app.db.repositories import save_customer, sync_agents
from app.queue.jobs import CHAT_KINDS, claim_chat_job, claim_job, enqueue
from app.staff.sessions import open_staff_session
from app.worker import build_context, run_chat_job
from tests.fakes import FakeGemini, text_response

TOKEN = "123456:SECRET-bot-token-value"
ADMIN = {"X-API-Key": "test-key"}
AGENT = "office-assistant"


@pytest.fixture
def api_calls(monkeypatch):
    calls: list[tuple[str, dict]] = []

    async def fake(token, method, payload=None):
        assert token == TOKEN
        calls.append((method, payload or {}))
        return {"id": 123456, "username": "acme_bot"} if method == "getMe" else True

    monkeypatch.setattr(telegram, "call", fake)
    return calls


def _sent(calls) -> list[str]:
    return [payload["text"] for method, payload in calls if method == "sendMessage"]


async def _connected(api, api_calls, *replies):
    client, application = api
    factory = application.state.session_factory
    async with factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=[AGENT], sources=[])
        session.add(User(id="dana", customer_id="acme_test", name="Dana", role="admin", allowed_agents=[]))
        session.add(Widget(id="w1", company_id="acme_test", public_key="pk1", agent_name=AGENT, greeting="Welcome to Acme"))
        await session.commit()
    saved = await client.put("/telegram/acme_test", json={"token": TOKEN, "widget_id": "w1"}, headers=ADMIN)
    assert saved.status_code == 200, saved.text
    assert TOKEN not in saved.text
    hook = next(payload for method, payload in api_calls if method == "setWebhook")
    ctx = build_context(application.state.settings)
    ctx.gemini = FakeGemini(list(replies))
    path = "/public/telegram/" + hook["url"].rsplit("/", 1)[-1]
    return client, factory, ctx, path, {"X-Telegram-Bot-Api-Secret-Token": hook["secret_token"]}


def _update(update_id: int, text: str, chat_type: str = "private") -> dict:
    return {"update_id": update_id, "message": {"chat": {"id": 77, "type": chat_type}, "from": {"first_name": "Noa"}, "text": text}}


async def _drain(factory, ctx) -> None:
    while await run_chat_job(factory, ctx):
        pass


async def _count(factory, model, *where) -> int:
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(model).where(*where))


async def test_token_is_never_returned_or_exported(api, api_calls):
    client, factory, _ctx, _path, _headers = await _connected(api, api_calls)
    shown = await client.get("/telegram/acme_test", headers=ADMIN)
    assert shown.json() == {"configured": True, "bot_username": "acme_bot", "widget_id": "w1"}
    async with factory() as session:
        bot = await session.scalar(select(TelegramBot))
        assert TOKEN not in bot.token_enc
        from app.core.company_data import delete_company, export_company

        with zipfile.ZipFile(io.BytesIO(await export_company(session, "acme_test"))) as archive:
            exported = "".join(archive.read(name).decode() for name in archive.namelist())
        assert "acme_bot" in exported
        assert TOKEN not in exported and bot.token_enc not in exported and bot.webhook_secret_hash not in exported
        await delete_company(session, "acme_test")
    assert await _count(factory, TelegramBot) == 0


async def test_removing_the_bot_removes_the_webhook(api, api_calls):
    client, factory, ctx, path, headers = await _connected(api, api_calls)
    await client.post(path, json=_update(1, "/start"), headers=headers)
    await _drain(factory, ctx)
    gone = await client.delete("/telegram/acme_test", headers=ADMIN)
    assert gone.json() == {"deleted": True, "webhook_removed": True}
    assert api_calls[-1][0] == "deleteWebhook"
    assert (await client.post(path, json=_update(2, "hi"), headers=headers)).status_code == 401


async def test_secret_check_dedupe_and_ignored_updates(api, api_calls):
    client, factory, _ctx, path, headers = await _connected(api, api_calls)
    for bad in ({}, {"X-Telegram-Bot-Api-Secret-Token": "wrong"}):
        assert (await client.post(path, json=_update(1, "hi"), headers=bad)).status_code == 401
    for body in (_update(2, "hi", "group"), _update(3, ""), {"update_id": 4}):
        assert (await client.post(path, json=body, headers=headers)).status_code == 200
    assert await _count(factory, Job, Job.kind.in_(CHAT_KINDS)) == 0
    for _ in range(2):
        assert (await client.post(path, json=_update(5, "hi"), headers=headers)).status_code == 200
    assert await _count(factory, Job, Job.kind.in_(CHAT_KINDS)) == 1


async def test_visitor_run_split_reply_start_and_closed(api, api_calls):
    long = "word " * 1500
    client, factory, ctx, path, headers = await _connected(api, api_calls, text_response(long), text_response("again"))
    await client.post(path, json=_update(1, "/start"), headers=headers)
    await client.post(path, json=_update(2, "What do you sell?"), headers=headers)
    await _drain(factory, ctx)
    sent = _sent(api_calls)
    assert sent[0] == "Welcome to Acme"
    assert len(sent) == 3 and all(len(part) <= 4000 for part in sent[1:])
    assert " ".join(sent[1:]).split() == long.split()
    offered = {spec.name for spec in ctx.gemini.calls[0]["declarations"]}
    assert offered and not offered & VISITOR_BLOCKED_TOOLS
    async with factory() as session:
        chat = await session.scalar(select(TelegramChat))
        first = await session.get(Conversation, chat.conversation_id)
        assert (first.channel, first.channel_address, first.user_id) == ("telegram", "77", None)
        assert first.contact_id and first.contact_session_id
        first.handled_by = "closed"
        await session.commit()
    await client.post(path, json=_update(3, "Hello again"), headers=headers)
    await _drain(factory, ctx)
    assert _sent(api_calls)[-1] == "again"
    assert await _count(factory, Conversation, Conversation.channel == "telegram") == 2


async def test_staff_reply_is_sent_without_a_second_message(api, api_calls):
    client, factory, ctx, path, headers = await _connected(api, api_calls)
    await client.post(path, json=_update(1, "I want to talk to a human"), headers=headers)
    await _drain(factory, ctx)
    async with factory() as session:
        conversation = await session.scalar(select(Conversation).where(Conversation.channel == "telegram"))
        assert conversation.handled_by == "human"
        staff = await open_staff_session(session, user_id="dana", customer_id="acme_test", platform_admin=False)
    before = await _count(factory, Message, Message.conversation_id == conversation.id)
    replied = await client.post(
        f"/conversations/{conversation.id}/reply", json={"text": "Dana here"}, headers={"X-Staff-Session": staff}
    )
    assert replied.status_code == 200, replied.text
    await _drain(factory, ctx)
    assert _sent(api_calls)[-1] == "Dana here"
    assert await _count(factory, Message, Message.conversation_id == conversation.id) == before + 1


async def test_each_chat_runs_in_order_and_apart_from_the_main_queue(session):
    first = await enqueue(session, "telegram_update", {"chat": "a"})
    await enqueue(session, "telegram_send", {"chat": "a"})
    other = await enqueue(session, "telegram_update", {"chat": "b"})
    assert await claim_job(session, "main") is None
    assert (await claim_chat_job(session, "w")).id == first.id
    assert (await claim_chat_job(session, "w")).id == other.id
    assert await claim_chat_job(session, "w") is None


async def test_setup_purpose_and_monitoring(api, api_calls):
    client, factory, ctx, path, headers = await _connected(api, api_calls, text_response("hi"))
    await client.post(path, json=_update(1, "Hello"), headers=headers)
    await _drain(factory, ctx)
    async with factory() as session:
        assert (await company_monitoring(session))["acme_test"]["telegram"] == 1
        session.add(User(id="root", customer_id=None, name="Root", role="platform_admin", allowed_agents=[]))
        await session.commit()
        root = {"X-Staff-Session": await open_staff_session(session, user_id="root", customer_id="acme_test", platform_admin=True)}
    url = "/staff/onboarding/acme_test"
    assert "telegram" in (await client.get(url, headers=root)).json()["purposes"]
    refused = await client.put(f"{url}/purposes", json={"purposes": []}, headers=root)
    assert refused.status_code == 400
    await client.delete("/telegram/acme_test", headers=ADMIN)
    chosen = await client.put(f"{url}/purposes", json={"purposes": ["telegram"]}, headers=root)
    assert chosen.json()["purposes"] == ["telegram"]
    cleared = await client.put(f"{url}/purposes", json={"purposes": []}, headers=root)
    assert cleared.json()["purposes"] == []
