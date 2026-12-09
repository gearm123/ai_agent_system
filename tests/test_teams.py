"""Staff talk to the assistant in Teams: the token check, linking, chat and card buttons. Fake Bot Framework."""

from __future__ import annotations

import io
import json
import struct
import time
import zipfile
from datetime import timedelta

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select

from app.channels import teams
from app.db.models import Approval, ChangeRecord, Conversation, CustomerConfig, Job, TeamsCard, TeamsTenant, User, utcnow
from app.db.repositories import save_customer, sync_agents
from app.queue.jobs import TEAMS_EVENT
from app.staff.sessions import open_staff_session
from app.worker import build_context, run_chat_job, run_once
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_change_decisions import CREATE, RULES
from tests.test_onboarding import _session
from tests.test_write_policy import UPDATE, WRITE_PATHS, _api_agent, backend  # noqa: F401

AGENT = "office-assistant"
APP_ID = "11111111-2222-3333-4444-555555555555"
SERVICE = "https://smba.trafficmanager.net/emea/"
TENANT = "tenant-acme"
ENDPOINT = "/public/teams/messages"
CHAT, CHAIN = "a:personal-chat", "19:abc@thread.tacv2;messageid=100"
EMAILS = {"U1": "Dana@acme.example", "U2": "boss@acme.example", "U3": "stranger@else.example"}
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ROOT: dict = {}


class FakeBotFramework:
    def __init__(self):
        self.sent: list[tuple[str, str, dict]] = []  # method, path, activity
        self.token_requests: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == teams.OPENID_URL:
            return httpx.Response(200, json={"jwks_uri": "https://login.botframework.com/v1/.well-known/keys"})
        if url.endswith("/.well-known/keys"):
            key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
            return httpx.Response(200, json={"keys": [{**key, "kid": "k1", "endorsements": ["msteams"]}]})
        if request.url.host == "login.microsoftonline.com":
            self.token_requests.append(request.url.path)
            return httpx.Response(200, json={"access_token": "bot-token", "expires_in": 3600})
        assert url.startswith(SERVICE) and request.headers["Authorization"] == "Bearer bot-token"
        path = request.url.path
        if request.method == "GET" and "/members/" in path:
            return httpx.Response(200, json={"email": EMAILS.get(path.rsplit("/", 1)[1], "")})
        self.sent.append((request.method, path, json.loads(request.content)))
        return httpx.Response(200, json={"id": f"900{len(self.sent)}"})

    def texts(self) -> list[str]:
        return [activity["text"] for _method, _path, activity in self.sent if "text" in activity]

    def cards(self, method: str = "POST") -> list[dict]:
        return [a["attachments"][0]["content"] for m, _path, a in self.sent if m == method and "attachments" in a]


@pytest.fixture
def framework(monkeypatch):
    fake = FakeBotFramework()
    monkeypatch.setattr(teams, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake)))
    monkeypatch.setattr(teams, "_keys", {"at": 0.0, "keys": {}})
    monkeypatch.setattr(teams, "_tokens", {})
    return fake


async def _setup(api, policy: str = "approve", link: bool = True):
    """dana is staff, boss an admin. policy: every write waits for approval, or runs."""
    client, application = api
    settings = application.state.settings
    settings.teams_bot_app_id, settings.teams_bot_app_password = APP_ID, "secret"
    async with application.state.session_factory() as session:
        await sync_agents(session)
        for company in ("acme_test", "other_test"):
            await save_customer(session, customer_id=company, name=company, agents=[AGENT], sources=[])
        session.add(CustomerConfig(
            customer_id="acme_test", write_policy={"default": policy, "rules": RULES if policy == "auto" else []},
            company_api_write_paths=WRITE_PATHS, company_api_paths=["/leads"],
        ))
        for user_id, role in (("dana", "staff"), ("boss", "admin")):
            session.add(User(id=user_id, customer_id="acme_test", name=user_id.title(), role=role,
                             email=f"{user_id}@acme.example", allowed_agents=[]))
        if link:
            session.add(TeamsTenant(company_id="acme_test", tenant_id=TENANT, service_url=SERVICE))
        await session.commit()
    ROOT.update(await _session(application, "root", "platform_admin", None))
    application.state.agents[AGENT] = _api_agent()
    return client, application


def _token(*, key=KEY, audience: str = APP_ID, expires: int = 600, service_url: str = SERVICE) -> dict:
    claims = {"iss": teams.ISSUER, "aud": audience, "exp": int(time.time()) + expires, "serviceurl": service_url}
    return {"Authorization": "Bearer " + jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})}


_ids = iter(range(1, 100000))


def _activity(text: str = "Hello", user: str = "U1", chat: str = CHAT, tenant: str = TENANT, **extra) -> dict:
    kind = "personal" if chat == CHAT else "channel"
    return {
        "type": "message", "id": str(next(_ids)), "channelId": "msteams", "serviceUrl": SERVICE, "text": text,
        "from": {"id": user}, "recipient": {"id": "28:bot"},
        "conversation": {"id": chat, "conversationType": kind, "tenantId": tenant}, **extra,
    }


def _mention(text: str) -> dict:
    return _activity(f"<at>Bot</at> {text}", chat=CHAIN,
                     entities=[{"type": "mention", "text": "<at>Bot</at>", "mentioned": {"id": "28:bot"}}])


async def _send(client, activity: dict, headers: dict | None = None):
    return await client.post(ENDPOINT, json=activity, headers=_token() if headers is None else headers)


async def _work(application, *replies) -> FakeGemini:
    ctx = build_context(application.state.settings)
    ctx.agents[AGENT] = _api_agent()
    ctx.gemini = FakeGemini([text_response(r) if isinstance(r, str) else r for r in replies])
    factory = application.state.session_factory
    while await run_chat_job(factory, ctx) or await run_once(factory, ctx):
        pass
    return ctx.gemini


async def _all(application, model) -> list:
    async with application.state.session_factory() as session:
        return list((await session.scalars(select(model))).all())


async def _web(application, user_id: str = "boss") -> dict:
    async with application.state.session_factory() as session:
        token = await open_staff_session(session, user_id=user_id, customer_id="acme_test", platform_admin=False)
    return {"X-Staff-Session": token}


async def _ask(client, application, *writes: dict, text: str = "Do it") -> None:
    await _send(client, _activity(text))
    made = [call_response("company_api_request", args, f"w{index}") for index, args in enumerate(writes)]
    await _work(application, *made, "Asked.")


async def _press(client, action: str, ref_id: str, user: str = "U2"):
    value = {"teams_action": action, "ref_id": ref_id}
    return await _send(client, _activity("", user=user, value=value, replyToId="9001"))


def _buttons(card: dict) -> list[str]:
    return [item["data"]["teams_action"] for item in card["actions"]]


async def test_the_token_is_checked(api, framework):
    client, application = await _setup(api)
    assert (await _send(client, _activity())).status_code == 200
    for headers in (
        {}, _token(audience="someone-else"), _token(expires=-1000), _token(key=OTHER_KEY),
        _token(service_url="https://smba.trafficmanager.net/other/"),
    ):
        assert (await _send(client, _activity(), headers)).status_code == 401
    assert len([job for job in await _all(application, Job) if job.kind == TEAMS_EVENT]) == 1


async def test_only_bot_framework_service_urls(api, framework):
    client, application = await _setup(api)
    assert teams.allowed_service_url(SERVICE) and teams.allowed_service_url("https://webchat.botframework.com/")
    for url in (
        "http://smba.trafficmanager.net/", "https://evil.trafficmanager.net/", "https://botframework.com.evil.example/",
        "https://smba.trafficmanager.net@evil.example/", "https://smba.trafficmanager.net:8443/",
    ):
        assert not teams.allowed_service_url(url), url
    bad = "https://evil.example/"
    sent = await _send(client, {**_activity(), "serviceUrl": bad}, _token(service_url=bad))
    assert sent.status_code == 403
    assert not [job for job in await _all(application, Job) if job.kind == TEAMS_EVENT]


async def test_a_link_code_works_once_and_expires(api, framework):
    client, application = await _setup(api, link=False)
    made = (await client.post("/teams/acme_test/code", headers=ROOT)).json()
    code = made["code"]
    assert code and not made["connected"]
    await _send(client, _activity(f"link {code}"))
    await _work(application)
    assert framework.texts()[-1].startswith("Linked.")
    status = (await client.get("/teams/acme_test", headers=ROOT)).json()
    assert status["connected"] and status["tenant_id"] == TENANT and status["code"] == ""

    await _send(client, _activity(f"link {code}", tenant="tenant-two"))
    await _work(application)
    assert framework.texts()[-1].startswith("That code is wrong")

    other = (await client.post("/teams/other_test/code", headers=ROOT)).json()["code"]
    await _send(client, _activity(f"link {other}"))  # one company per tenant
    await _work(application)
    assert framework.texts()[-1].startswith("This organization is already linked")

    async with application.state.session_factory() as session:
        row = await session.scalar(select(TeamsTenant).where(TeamsTenant.company_id == "other_test"))
        row.link_expires_at = utcnow() - timedelta(minutes=1)
        await session.commit()
    await _send(client, _activity(f"link {other}", tenant="tenant-two"))
    await _work(application)
    assert framework.texts()[-1].startswith("That code is wrong")

    gone = await client.delete("/teams/acme_test", headers=ROOT)
    assert gone.status_code == 200 and not gone.json()["connected"]
    staff = await _session(application, "chief", "admin", "acme_test")
    assert (await client.post("/teams/acme_test/code", headers=staff)).status_code == 403


@pytest.mark.parametrize("text,reply", [("Hi", "This organization isn't linked"), ("שלום", "הארגון הזה")])
async def test_an_unlinked_tenant_gets_one_short_reply(api, framework, text, reply):
    client, application = await _setup(api, link=False)
    await _send(client, _activity(text))
    gemini = await _work(application)
    assert len(framework.texts()) == 1 and framework.texts()[0].startswith(reply) and not gemini.calls


@pytest.mark.parametrize("text,reply", [("Hi", "I can't match you"), ("שלום", "לא מצאתי")])
async def test_an_unlinked_user_gets_one_short_reply(api, framework, text, reply):
    client, application = await _setup(api)
    await _send(client, _activity(text, user="U3"))
    gemini = await _work(application)
    assert len(framework.texts()) == 1 and framework.texts()[0].startswith(reply) and not gemini.calls
    assert await _all(application, Conversation) == []


async def test_a_personal_chat_keeps_its_conversation_and_the_token_is_cached(api, framework):
    client, application = await _setup(api)
    await _send(client, _activity("What is new?"))
    assert not framework.sent  # answered by the worker, not the request
    await _work(application, "## News\nTwo <orders>")
    assert framework.sent[-1][1] == f"/emea/v3/conversations/{CHAT}/activities"
    assert framework.texts() == ["**News**\n\nTwo &lt;orders&gt;"]
    await _send(client, _activity("And then?"))
    gemini = await _work(application, "Nothing else.")
    assert "What is new?" in str(gemini.calls[0])
    (conversation,) = await _all(application, Conversation)
    assert (conversation.user_id, conversation.channel, conversation.agent_name) == ("dana", "teams", AGENT)
    assert len(framework.token_requests) == 1 and "botframework.com" in framework.token_requests[0]
    listed = (await client.get("/staff/conversations", headers=await _web(application, "dana"))).json()
    assert [(item["id"], item["channel"]) for item in listed] == [(conversation.id, "teams")]


async def test_a_mention_runs_and_its_reply_chain_is_reused(api, framework):
    client, application = await _setup(api)
    await _send(client, _activity("not for the bot", chat=CHAIN))
    await _send(client, _mention("status"))
    await _work(application, "Fine.")
    await _send(client, _mention("again"))
    await _work(application, "Still fine.")
    (conversation,) = await _all(application, Conversation)
    assert conversation.title == "status"
    assert framework.texts() == ["Fine.", "Still fine."]
    assert {path for _m, path, _a in framework.sent} == {f"/emea/v3/conversations/{CHAIN}/activities"}


async def test_approve_by_card_with_a_double_click(api, backend, framework):
    client, application = await _setup(api)
    await _ask(client, application, UPDATE)
    (card,) = await _all(application, TeamsCard)
    assert _buttons(framework.cards()[-1]) == ["approve", "reject"] and backend.writes == []
    await _press(client, "approve", card.ref_id)
    await _press(client, "approve", card.ref_id)
    await _work(application, "The lead is updated.")
    assert (await _all(application, Approval))[0].status == "executed" and len(backend.writes) == 1
    updated = framework.cards("PUT")[-1]
    assert _buttons(updated) == [] and "Approved by Boss" in json.dumps(updated)
    assert "This was already decided." in framework.texts() and "The lead is updated." in framework.texts()
    assert not [text for text in framework.texts() if "Status:" in text]


async def test_reject_by_card_and_refusals(api, backend, framework):
    client, application = await _setup(api)
    await _ask(client, application, UPDATE)
    (card,) = await _all(application, TeamsCard)
    await _press(client, "approve", card.ref_id, user="U1")  # staff may not approve
    await _press(client, "reject", card.ref_id, user="U3")  # no staff account
    await _work(application)
    assert framework.texts().count("You can't decide this.") == 2
    assert (await _all(application, Approval))[0].status == "pending"
    await _press(client, "reject", card.ref_id)
    await _work(application, "I did not change it.")
    assert (await _all(application, Approval))[0].status == "rejected" and backend.writes == []
    assert "Rejected by Boss" in json.dumps(framework.cards("PUT")[-1])
    assert framework.texts()[-1] == "I did not change it."


async def test_a_staff_app_decision_updates_the_card(api, backend, framework):
    client, application = await _setup(api)
    await _ask(client, application, UPDATE)
    (card,) = await _all(application, TeamsCard)
    done = await client.post(f"/staff/approvals/{card.ref_id}/reject", headers=await _web(application), json={"reason": "no"})
    assert done.status_code == 200
    await _work(application, "Not done.")
    updated = framework.cards("PUT")[-1]
    assert _buttons(updated) == [] and "Rejected by Boss" in json.dumps(updated)


@pytest.mark.parametrize("action,said,status", [("accept", "Accepted by Boss", "accepted"), ("revert", "Rejected by Boss", "")])
async def test_changes_are_decided_by_card(api, backend, framework, action, said, status):
    client, application = await _setup(api, "auto")
    await _ask(client, application, UPDATE if status else CREATE)
    (card,) = await _all(application, TeamsCard)
    assert _buttons(framework.cards()[-1]) == ["accept", "revert"]
    await _press(client, action, card.ref_id)
    await _work(application)
    updated = framework.cards("PUT")[-1]
    assert _buttons(updated) == [] and said in json.dumps(updated)
    if status:
        assert (await _all(application, ChangeRecord))[0].status == status
    else:
        assert ("DELETE", "/leads/213") in backend.writes
    writes = list(backend.writes)
    await _press(client, action, card.ref_id)
    await _work(application)
    assert backend.writes == writes and framework.texts()[-1] == "This was already decided."


async def test_at_the_usage_limit_the_staff_message_is_the_reply(api, framework, monkeypatch):
    from app.core import usage_limit

    client, application = await _setup(api)

    async def full(*_args):
        return True

    monkeypatch.setattr(usage_limit, "blocked", full)
    await _send(client, _activity())
    gemini = await _work(application)
    assert framework.texts() == [teams.markdown(usage_limit.STAFF_BLOCKED_EN)] and not gemini.calls


async def test_the_app_package(api, framework):
    client, _application = await _setup(api)
    got = await client.get("/teams/acme_test/package", headers=ROOT)
    assert got.status_code == 200
    with zipfile.ZipFile(io.BytesIO(got.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        sizes = {name: struct.unpack(">II", archive.read(name)[16:24]) for name in ("color.png", "outline.png")}
    assert manifest["id"] == APP_ID and manifest["bots"][0]["botId"] == APP_ID
    assert manifest["bots"][0]["scopes"] == ["personal", "team", "groupChat"]
    assert sizes == {"color.png": (192, 192), "outline.png": (32, 32)}


def test_markdown_for_teams():
    text = "# T\n- a\n- b\n| x | y |\n|---|---|\n`<k>`"
    assert teams.markdown(text) == "**T**\n- a\n- b\n\n```\n| x | y |\n|---|---|\n```\n`<k>`"
