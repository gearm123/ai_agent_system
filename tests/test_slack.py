"""Staff talk to the assistant in Slack: install, events, user linking and threads. Fake Slack API."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import select

from app.channels import slack
from app.db.models import Conversation, Customer, CustomerConfig, Job, SlackWorkspace, User
from app.db.repositories import save_customer, sync_agents
from app.queue.jobs import SLACK_EVENT
from app.security.crypto import decrypt_text
from app.staff.sessions import open_staff_session
from app.worker import build_context, run_chat_job
from tests.fakes import FakeGemini, text_response
from tests.test_onboarding import _session

AGENT = "office-assistant"
SECRET, BOT_TOKEN, TEAM, BOT = "signing-secret", "xoxb-SECRET-bot", "T100", "UBOT"
EVENTS = "/public/slack/events"
ROOT: dict = {}


@pytest.fixture
def calls(monkeypatch):
    made: list[tuple[str, str, dict]] = []
    emails = {"U1": "Dana@acme.example", "U2": "stranger@else.example"}

    async def fake(method, token="", data=None):
        made.append((method, token, data or {}))
        if method == "oauth.v2.access":
            return {"ok": True, "access_token": BOT_TOKEN, "bot_user_id": BOT, "team": {"id": TEAM, "name": "Acme HQ"}}
        if method == "users.info":
            return {"ok": True, "user": {"profile": {"email": emails.get(data["user"], "")}}}
        return {"ok": True}

    monkeypatch.setattr(slack, "call", fake)
    return made


async def _setup(api):
    client, application = api
    settings = application.state.settings
    settings.slack_client_id, settings.slack_client_secret, settings.slack_signing_secret = "cid", "csecret", SECRET
    async with application.state.session_factory() as session:
        await sync_agents(session)
        for company in ("acme_test", "other_test"):
            await save_customer(session, customer_id=company, name=company, agents=[AGENT], sources=[])
            if await session.get(CustomerConfig, company) is None:
                session.add(CustomerConfig(customer_id=company))
        session.add(User(id="dana", customer_id="acme_test", name="Dana", role="staff", email="dana@acme.example", allowed_agents=[]))
        await session.commit()
    ROOT.update(await _session(application, "root", "platform_admin", None))
    return client, application


async def _install(client, company: str = "acme_test"):
    made = await client.post(f"/slack/{company}/link", headers=ROOT)
    assert made.status_code == 200, made.text
    path = urlparse(made.json()["link"]["url"]).path
    sent = await client.get(f"{path}/go")
    assert sent.status_code == 302, sent.text
    query = parse_qs(urlparse(sent.headers["location"]).query)
    assert query["redirect_uri"] == ["http://127.0.0.1:8000/slack/oauth/callback"]
    assert query["scope"] == [",".join(slack.SCOPES)]
    return await client.get("/slack/oauth/callback", params={"state": query["state"][0], "code": "c"})


def _headers(body: bytes, *, at: int | None = None, secret: str = SECRET) -> dict:
    stamp = str(at or int(time.time()))
    digest = hmac.new(secret.encode(), f"v0:{stamp}:".encode() + body, hashlib.sha256).hexdigest()
    return {"X-Slack-Request-Timestamp": stamp, "X-Slack-Signature": f"v0={digest}", "Content-Type": "application/json"}


async def _send(client, data: dict, headers: dict | None = None, **signing):
    body = json.dumps(data).encode()
    return await client.post(EVENTS, content=body, headers={**_headers(body, **signing), **(headers or {})})


def _event(ts: str, text: str = "Hello", user: str = "U1", thread: str | None = None, **extra) -> dict:
    event = {"type": "message", "channel_type": "im", "channel": "D1", "user": user, "ts": ts, "text": text, **extra}
    if thread:
        event["thread_ts"] = thread
    return {"type": "event_callback", "team_id": TEAM, "event": event}


async def _work(application, *replies: str) -> FakeGemini:
    ctx = build_context(application.state.settings)
    ctx.gemini = FakeGemini([text_response(reply) for reply in replies])
    while await run_chat_job(application.state.session_factory, ctx):
        pass
    return ctx.gemini


def _posts(calls) -> list[dict]:
    return [data for method, _token, data in calls if method == "chat.postMessage"]


async def _all(application, model) -> list:
    async with application.state.session_factory() as session:
        return list((await session.scalars(select(model))).all())


async def test_signature_and_url_verification(api, calls):
    client, _application = await _setup(api)
    ask = {"type": "url_verification", "challenge": "abc"}
    assert (await _send(client, ask)).json() == {"challenge": "abc"}
    assert (await _send(client, ask, secret="wrong")).status_code == 401
    assert (await _send(client, ask, at=int(time.time()) - 301)).status_code == 401
    assert (await client.post(EVENTS, json=ask)).status_code == 401


async def test_install_stores_an_encrypted_token_and_disconnect_revokes_it(api, calls):
    client, application = await _setup(api)
    assert (await _install(client)).status_code == 200
    (row,) = await _all(application, SlackWorkspace)
    assert (row.company_id, row.team_id, row.team_name) == ("acme_test", TEAM, "Acme HQ")
    assert BOT_TOKEN not in row.bot_token_enc
    assert decrypt_text(application.state.settings, row.bot_token_enc) == BOT_TOKEN
    shown = await client.get("/slack/acme_test", headers=ROOT)
    assert shown.json()["team_name"] == "Acme HQ" and shown.json()["link"]["url"] == ""
    assert BOT_TOKEN not in shown.text

    taken = await _install(client, "other_test")  # one company per workspace
    assert taken.status_code == 409
    assert len(await _all(application, SlackWorkspace)) == 1

    gone = await client.delete("/slack/acme_test", headers=ROOT)
    assert gone.status_code == 200 and gone.json()["connected"] is False
    assert ("auth.revoke", BOT_TOKEN, {}) in calls
    assert await _all(application, SlackWorkspace) == []


async def test_company_admins_cannot_manage_it(api, calls):
    client, application = await _setup(api)
    staff = await _session(application, "boss", "admin", "acme_test")
    assert (await client.post("/slack/acme_test/link", headers=staff)).status_code == 403
    assert (await client.delete("/slack/acme_test", headers=staff)).status_code == 403


async def test_dm_runs_in_a_thread_and_a_follow_up_keeps_the_conversation(api, calls):
    client, application = await _setup(api)
    await _install(client)
    assert (await _send(client, _event("1.1", "What is new?"))).status_code == 200
    assert not _posts(calls)  # answered by the worker, not the request
    await _work(application, "## News\n**Two** [orders](https://x.example/o)")
    assert _posts(calls) == [{"channel": "D1", "thread_ts": "1.1", "text": "*News*\n*Two* <https://x.example/o|orders>"}]

    await _send(client, _event("1.2", "And then?", thread="1.1"))
    gemini = await _work(application, "Nothing else.")
    assert "What is new?" in str(gemini.calls[0])  # the thread keeps its context
    (conversation,) = await _all(application, Conversation)
    assert (conversation.user_id, conversation.channel, conversation.agent_name) == ("dana", "slack", AGENT)
    assert _posts(calls)[-1]["thread_ts"] == "1.1"

    async with application.state.session_factory() as session:
        token = await open_staff_session(session, user_id="dana", customer_id="acme_test", platform_admin=False)
    listed = (await client.get("/staff/conversations", headers={"X-Staff-Session": token})).json()
    assert [(item["id"], item["channel"]) for item in listed] == [(conversation.id, "slack")]


async def test_a_mention_in_a_channel_runs_without_the_mention_text(api, calls):
    client, application = await _setup(api)
    await _install(client)
    await _send(client, _event("2.1", f"<@{BOT}> status", type="app_mention", channel_type="channel", channel="C1"))
    await _work(application, "Fine.")
    assert _posts(calls) == [{"channel": "C1", "thread_ts": "2.1", "text": "Fine."}]
    (conversation,) = await _all(application, Conversation)
    assert conversation.title == "status"


@pytest.mark.parametrize("text,reply", [("Hi", "I can't match you"), ("שלום", "לא מצאתי")])
async def test_an_unlinked_user_gets_one_short_reply(api, calls, text, reply):
    client, application = await _setup(api)
    await _install(client)
    await _send(client, _event("3.1", text, user="U2"))
    gemini = await _work(application)
    (post,) = _posts(calls)
    assert post["text"].startswith(reply) and not gemini.calls
    assert await _all(application, Conversation) == []


async def test_bot_messages_retries_and_repeats_are_ignored(api, calls):
    client, application = await _setup(api)
    await _install(client)
    for data, headers in (
        (_event("4.1", bot_id="B1"), None),
        (_event("4.2", user=BOT), None),
        (_event("4.3", subtype="message_changed"), None),
        (_event("4.4", channel_type="channel"), None),
        (_event("4.5"), {"X-Slack-Retry-Num": "1"}),
        ({**_event("4.6"), "team_id": "T999"}, None),
    ):
        assert (await _send(client, data, headers)).status_code == 200
    assert not [job for job in await _all(application, Job) if job.kind == SLACK_EVENT]
    await _send(client, _event("4.7"))
    await _send(client, _event("4.7"))
    assert len([job for job in await _all(application, Job) if job.kind == SLACK_EVENT]) == 1


async def test_at_the_usage_limit_the_staff_message_is_the_reply(api, calls, monkeypatch):
    from app.core import usage_limit

    client, application = await _setup(api)
    await _install(client)

    async def full(*_args):
        return True

    monkeypatch.setattr(usage_limit, "blocked", full)
    await _send(client, _event("5.1"))
    gemini = await _work(application)
    assert [post["text"] for post in _posts(calls)] == [usage_limit.STAFF_BLOCKED_EN]
    assert not gemini.calls


async def test_a_later_message_reaches_the_thread_and_nothing_after_disconnect(api, calls):
    from app.channels.deliver import push_external

    client, application = await _setup(api)
    await _install(client)
    await _send(client, _event("6.1"))
    await _work(application, "Hi.")
    (conversation,) = await _all(application, Conversation)
    async with application.state.session_factory() as session:
        await push_external(conversation, "**Done**", session=session, settings=application.state.settings)
    assert _posts(calls)[-1] == {"channel": "D1", "thread_ts": "6.1", "text": "*Done*"}
    await client.delete("/slack/acme_test", headers=ROOT)
    before = len(_posts(calls))
    async with application.state.session_factory() as session:
        await push_external(conversation, "late", session=session, settings=application.state.settings)
    assert len(_posts(calls)) == before


def test_mrkdwn_and_split():
    text = "# T\n- *a* & <b>\n~~c~~ `**x**`\n```python\n**y**\n```"
    assert slack.mrkdwn(text) == "*T*\n• _a_ &amp; &lt;b&gt;\n~c~ `**x**`\n```\n**y**\n```"
    pieces = slack.split("```\n" + "line\n" * 100 + "```", 120)
    assert len(pieces) > 1 and all(len(piece) <= 120 and piece.count("```") == 2 for piece in pieces)
