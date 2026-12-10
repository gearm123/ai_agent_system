"""A company's LINE channel, against a fake LINE API."""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from sqlalchemy import func, select

from app.channels import line, line_chat
from app.channels.deliver import push_external
from app.db.models import Contact, Conversation, Job, LineChat, LineConnection, User, Widget
from app.db.repositories import save_customer, sync_agents
from app.queue.jobs import CHAT_KINDS
from app.staff.sessions import open_staff_session
from app.worker import build_context, run_chat_job
from tests.fakes import FakeGemini, text_response

SECRET = "SECRET-line-channel-secret"
TOKEN = "SECRET-line-access-token"
ADMIN = {"X-API-Key": "test-key"}
AGENT = "office-assistant"
BOT = "U" + "b0" * 16
USER = "U" + "c1" * 16
PATH = "/public/line/webhook"
BODY = {"channel_id": "1234567890", "channel_secret": SECRET, "access_token": TOKEN, "widget_id": "w1"}


class FakeLine:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict]] = []  # ("reply" or "push", body)
        self.expired = False
        self.language = "en"

    async def call(self, token, method, path, data=None, retry_key=""):
        assert token == TOKEN
        if path == "info":
            return {"userId": BOT, "displayName": "Acme Bot"}
        if path.startswith("profile/"):
            return {"displayName": "Somchai", "language": self.language}
        kind = path.removeprefix("message/")
        if kind == "reply" and self.expired:
            raise line.LineError("LINE request failed: Invalid reply token", 400)
        assert kind == "reply" or retry_key
        self.sent.append((kind, data))
        return {}

    def texts(self) -> list[str]:
        return [message["text"] for _kind, body in self.sent for message in body["messages"]]


@pytest.fixture
def fake(monkeypatch):
    double = FakeLine()
    monkeypatch.setattr(line, "call", double.call)
    return double


async def _connected(api, *replies):
    client, application = api
    factory = application.state.session_factory
    async with factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=[AGENT], sources=[])
        session.add(User(id="dana", customer_id="acme_test", name="Dana", role="admin", allowed_agents=[]))
        session.add(Widget(id="w1", company_id="acme_test", public_key="pk1", agent_name=AGENT, greeting="Welcome to Acme!"))
        await session.commit()
    saved = await client.put("/line/acme_test", json=BODY, headers=ADMIN)
    assert saved.status_code == 200, saved.text
    ctx = build_context(application.state.settings)
    ctx.gemini = FakeGemini(list(replies))
    return client, factory, ctx, saved


def _event(event_id: str, text: str = "hi", *, kind: str = "message", message: str = "text", source: str = "user", user: str = USER):
    event = {"type": kind, "webhookEventId": event_id, "mode": "active", "source": {"type": source, "userId": user}}
    if kind != "unfollow":
        event["replyToken"] = f"token-{event_id}"
    if kind == "message":
        event["message"] = {"type": message, **({"text": text} if message == "text" else {})}
    return event


async def _post(client, *events, secret: str = SECRET, destination: str = BOT):
    raw = json.dumps({"destination": destination, "events": list(events)}).encode()
    return await client.post(PATH, content=raw, headers={"X-Line-Signature": line.signature(secret, raw)})


async def _drain(factory, ctx) -> None:
    while await run_chat_job(factory, ctx):
        pass


async def _send(client, factory, ctx, *events) -> None:
    assert (await _post(client, *events)).status_code == 200
    await _drain(factory, ctx)


async def _count(factory, model, *where) -> int:
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(model).where(*where))


async def _staff(factory, conversation_id: str) -> tuple[str, dict]:
    async with factory() as session:
        token = await open_staff_session(session, user_id="dana", customer_id="acme_test", platform_admin=False)
    return f"/conversations/{conversation_id}/reply", {"X-Staff-Session": token}


async def test_secrets_are_never_returned_or_exported(api, fake):
    client, factory, _ctx, saved = await _connected(api)
    shown = await client.get("/line/acme_test", headers=ADMIN)
    tested = await client.post("/line/acme_test/test", headers=ADMIN)
    kept = await client.put("/line/acme_test", json={"channel_id": "1234567890", "widget_id": "w1"}, headers=ADMIN)
    assert shown.json() == saved.json() == tested.json() == kept.json()
    assert shown.json()["bot_name"] == "Acme Bot" and shown.json()["webhook_url"].endswith(PATH)
    for response in (saved, shown, tested, kept):
        assert SECRET not in response.text and TOKEN not in response.text
    async with factory() as session:
        row = await session.scalar(select(LineConnection))
        assert row.bot_user_id == BOT and TOKEN not in row.token_enc and SECRET not in row.secret_enc
        from app.core.company_data import delete_company, export_company

        with zipfile.ZipFile(io.BytesIO(await export_company(session, "acme_test"))) as archive:
            exported = "".join(archive.read(name).decode() for name in archive.namelist())
        assert BOT in exported
        assert not [value for value in (SECRET, TOKEN, row.token_enc, row.secret_enc) if value in exported]
        await delete_company(session, "acme_test")
    assert await _count(factory, LineConnection) == 0


async def test_signature_routing_groups_and_duplicates(api, fake):
    client, factory, ctx, _saved = await _connected(api)
    assert (await _post(client, _event("e1"), secret="wrong")).status_code == 403
    assert (await client.post(PATH, json={"destination": BOT, "events": [_event("e1")]})).status_code == 403
    assert (await _post(client, _event("e1"), destination="U" + "f" * 32)).status_code == 200
    assert (await _post(client)).status_code == 200  # the console's Verify button
    assert (await _post(client, _event("e1", source="group"), _event("e2", source="room"))).status_code == 200
    assert await _count(factory, Job, Job.kind.in_(CHAT_KINDS)) == 0
    for _ in range(2):
        assert (await _post(client, _event("e3"), _event("e4"))).status_code == 200
    assert await _count(factory, Job, Job.kind.in_(CHAT_KINDS)) == 2


async def test_text_runs_the_agent_and_replies_with_the_reply_token(api, fake):
    client, factory, ctx, _saved = await _connected(api, text_response("**Hello** there"), text_response("Second"))
    await _send(client, factory, ctx, _event("e1", "What do you sell?"))
    assert fake.sent == [("reply", {"replyToken": "token-e1", "messages": [{"type": "text", "text": "Hello there"}]})]
    assert "LINE chat" in str(ctx.gemini.calls[0]["system_instruction"])
    await _send(client, factory, ctx, _event("e2", "And prices?"))
    async with factory() as session:
        conversation = await session.scalar(select(Conversation))
        assert (conversation.channel, conversation.channel_address, conversation.user_id) == ("line", USER, None)
        assert (await session.get(Contact, conversation.contact_id)).name == "Somchai"
    assert await _count(factory, Conversation) == 1


async def test_expired_reply_token_falls_back_to_push(api, fake):
    client, factory, ctx, _saved = await _connected(api, text_response("Hello"))
    fake.expired = True
    await _send(client, factory, ctx, _event("e1"))
    assert fake.sent == [("push", {"to": USER, "messages": [{"type": "text", "text": "Hello"}]})]


async def test_long_reply_is_split_into_at_most_five(api, fake):
    client, factory, ctx, _saved = await _connected(api, text_response("word " * 7000))
    await _send(client, factory, ctx, _event("e1"))
    assert len(fake.sent) == 1 and len(fake.texts()) == 5 and all(len(part) <= 5000 for part in fake.texts())
    emoji = line_chat.message_parts("😀" * 6000)
    assert all(len(part.encode("utf-16-le")) // 2 <= 5000 for part in emoji) and "".join(emoji) == "😀" * 6000


async def test_follow_welcomes_and_unfollow_stops_sends(api, fake):
    client, factory, ctx, _saved = await _connected(api)
    await _send(client, factory, ctx, _event("f1", kind="follow"))
    assert fake.sent[0][0] == "reply" and fake.texts() == ["Welcome to Acme!"] and not ctx.gemini.calls
    await _send(client, factory, ctx, _event("e1", "I want to talk to a human"))
    await _send(client, factory, ctx, _event("u1", kind="unfollow"))
    assert await _count(factory, LineChat, LineChat.unfollowed_at.is_not(None)) == 1
    async with factory() as session:
        conversation = await session.scalar(select(Conversation))
        with pytest.raises(RuntimeError, match="unfollowed"):
            await push_external(conversation, "Reminder", session=session, settings=ctx.settings)
    url, staff = await _staff(factory, conversation.id)
    assert (await client.post(url, json={"text": "Hello?"}, headers=staff)).status_code == 409
    assert len(fake.sent) == 2
    await _send(client, factory, ctx, _event("f2", kind="follow"))
    assert await _count(factory, LineChat, LineChat.unfollowed_at.is_not(None)) == 0


async def test_follow_without_a_greeting_sends_nothing(api, fake):
    client, factory, ctx, _saved = await _connected(api)
    async with factory() as session:
        (await session.get(Widget, "w1")).greeting = ""
        await session.commit()
    await _send(client, factory, ctx, _event("f1", kind="follow"))
    assert fake.sent == []


@pytest.mark.parametrize("language", ["en", "he", "th"])
async def test_non_text_gets_one_polite_reply(api, fake, language):
    client, factory, ctx, _saved = await _connected(api)
    fake.language = language
    await _send(client, factory, ctx, _event("e1", message="sticker"))
    assert fake.texts() == [line_chat.TEXT_ONLY[language]] and not ctx.gemini.calls


async def test_non_text_uses_the_language_last_written(api, fake):
    client, factory, ctx, _saved = await _connected(api, text_response("ok"))
    await _send(client, factory, ctx, _event("e1", "สวัสดี"))
    await _send(client, factory, ctx, _event("e2", message="image"))
    assert fake.texts()[-1] == line_chat.TEXT_ONLY["th"]


async def test_handoff_and_staff_reply_go_out_by_push(api, fake):
    client, factory, ctx, _saved = await _connected(api)
    await _send(client, factory, ctx, _event("e1", "I want to talk to a human"))
    async with factory() as session:
        conversation = await session.scalar(select(Conversation))
        assert conversation.handled_by == "human"
    url, staff = await _staff(factory, conversation.id)
    assert (await client.post(url, json={"text": "Dana here"}, headers=staff)).status_code == 200
    await _drain(factory, ctx)
    assert fake.sent[-1] == ("push", {"to": USER, "messages": [{"type": "text", "text": "Dana here"}]})
    before = len(fake.sent)
    await _send(client, factory, ctx, _event("e2", message="sticker"))
    assert len(fake.sent) == before


async def test_usage_limit_gives_the_visitor_message(api, fake, monkeypatch):
    client, factory, ctx, _saved = await _connected(api)

    async def full(*_args):
        return True

    monkeypatch.setattr("app.core.usage_limit.blocked", full)
    await _send(client, factory, ctx, _event("e1", "price?"))
    assert "unavailable right now" in fake.texts()[0] and not ctx.gemini.calls


async def test_rate_limit_per_user(api, fake):
    client, factory, _ctx, _saved = await _connected(api)
    for number in range(35):
        assert (await _post(client, _event(f"e{number}"))).status_code == 200
    assert await _count(factory, Job, Job.kind.in_(CHAT_KINDS)) == 30
    await _post(client, _event("other", user="U" + "d2" * 16), _event("u1", kind="unfollow"))
    assert await _count(factory, Job, Job.kind.in_(CHAT_KINDS)) == 32
