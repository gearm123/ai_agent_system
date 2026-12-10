"""A company's Twilio number for SMS, and the send_sms tool, against a fake Twilio."""

from __future__ import annotations

import io
import zipfile
from datetime import timedelta
from urllib.parse import urlencode

import pytest
from sqlalchemy import func, select

from app.channels import sms_chat, twilio
from app.channels.deliver import push_external
from app.core.approvals import execute_approval
from app.core.runner import run_agent
from app.db.models import Approval, ChangeRecord, Conversation, CustomerConfig, Job, SmsOptOut, TwilioConnection, User, Widget, utcnow
from app.db.repositories import save_customer, sync_agents
from app.queue.jobs import CHAT_KINDS
from app.staff.sessions import open_staff_session
from app.worker import build_context, run_chat_job
from tests.fakes import FakeGemini, call_response, text_response

SID = "AC" + "a1" * 16
TOKEN = "SECRET-twilio-auth-token"
ADMIN = {"X-API-Key": "test-key"}
AGENT = "office-assistant"
NUMBER = "+97230000000"
CUSTOMER = "+972501234567"


@pytest.fixture
def fake(monkeypatch):
    sent: list[dict] = []

    async def call(account_sid, token, method, path, data=None):
        assert (account_sid, token) == (SID, TOKEN)
        if method == "GET":
            return {"incoming_phone_numbers": [{"phone_number": data["PhoneNumber"], "capabilities": {"sms": True}}]}
        sent.append(dict(data))
        return {"sid": f"SM{len(sent)}"}

    monkeypatch.setattr(twilio, "call", call)
    return sent


async def _connected(api, *replies):
    client, application = api
    factory = application.state.session_factory
    async with factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=[AGENT], sources=[])
        session.add(User(id="dana", customer_id="acme_test", name="Dana", role="admin", allowed_agents=[]))
        session.add(Widget(id="w1", company_id="acme_test", public_key="pk1", agent_name=AGENT))
        await session.commit()
    body = {"account_sid": SID, "auth_token": TOKEN, "phone_number": "+972 3-000-0000", "widget_id": "w1"}
    saved = await client.put("/twilio/acme_test", json=body, headers=ADMIN)
    assert saved.status_code == 200, saved.text
    ctx = build_context(application.state.settings)
    ctx.gemini = FakeGemini(list(replies))
    return client, factory, ctx, saved


async def _post(client, ctx, sid: str, text: str = "hi", *, token: str = TOKEN, to: str = NUMBER, sender: str = CUSTOMER):
    params = {"MessageSid": sid, "From": sender, "To": to, "Body": text, "NumMedia": "0"}
    url = ctx.settings.public_base_url.rstrip("/") + "/public/twilio/sms"
    headers = {"X-Twilio-Signature": twilio.signature(token, url, params), "Content-Type": "application/x-www-form-urlencoded"}
    return await client.post("/public/twilio/sms", content=urlencode(params), headers=headers)


async def _drain(factory, ctx) -> None:
    while await run_chat_job(factory, ctx):
        pass


async def _count(factory, model, *where) -> int:
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(model).where(*where))


def _bodies(sent) -> list[str]:
    return [item["Body"] for item in sent]


async def test_signature_is_what_twilio_documents():
    params = {"CallSid": "CA1234567890ABCDE", "Caller": "+14158675309", "Digits": "1234", "From": "+14158675309", "To": "+18005551212"}
    assert twilio.signature("12345", "https://mycompany.com/myapp.php?foo=1&bar=2", params) == "RSOYDt4T1cUTdK1PDd93/VVr8B8="


async def test_token_is_never_returned_or_exported(api, fake):
    client, factory, _ctx, saved = await _connected(api)
    shown = await client.get("/twilio/acme_test", headers=ADMIN)
    assert shown.json() == saved.json() and shown.json()["phone_number"] == NUMBER
    assert shown.json()["webhook_url"].endswith("/public/twilio/sms")
    assert TOKEN not in saved.text and TOKEN not in shown.text
    tested = await client.post("/twilio/acme_test/test", headers=ADMIN)
    assert tested.json() == {"ok": True, "phone_number": NUMBER}
    kept = await client.put("/twilio/acme_test", json={"account_sid": SID, "phone_number": NUMBER, "widget_id": "w1"}, headers=ADMIN)
    assert kept.json() == shown.json()
    async with factory() as session:
        row = await session.scalar(select(TwilioConnection))
        assert TOKEN not in row.token_enc
        session.add(SmsOptOut(company_id="acme_test", phone=CUSTOMER))
        await session.commit()
        from app.core.company_data import delete_company, export_company

        with zipfile.ZipFile(io.BytesIO(await export_company(session, "acme_test"))) as archive:
            exported = "".join(archive.read(name).decode() for name in archive.namelist())
        assert NUMBER in exported and TOKEN not in exported and row.token_enc not in exported
        await delete_company(session, "acme_test")
    assert await _count(factory, TwilioConnection) == 0 and await _count(factory, SmsOptOut) == 0


async def test_signature_routing_and_duplicates(api, fake):
    client, factory, ctx, _saved = await _connected(api)
    assert (await _post(client, ctx, "SM1", token="wrong")).status_code == 403
    assert (await client.post("/public/twilio/sms", content=urlencode({"To": NUMBER, "From": CUSTOMER}))).status_code == 403
    unknown = await _post(client, ctx, "SM1", to="+972399999999")
    assert unknown.status_code == 200 and "<Response></Response>" in unknown.text
    assert await _count(factory, Job, Job.kind.in_(CHAT_KINDS)) == 0
    for _ in range(2):
        answered = await _post(client, ctx, "SM2")
        assert answered.status_code == 200 and answered.headers["content-type"].startswith("text/xml")
    assert await _count(factory, Job, Job.kind.in_(CHAT_KINDS)) == 1


async def test_agent_replies_without_markdown_and_split(api, fake):
    long = "**Hello** see [our page](https://example.com/a_b_c)\n" + "word " * 500
    client, factory, ctx, _saved = await _connected(api, text_response(long), text_response("Second"))
    await _post(client, ctx, "SM1", "What do you sell?")
    await _drain(factory, ctx)
    bodies = _bodies(fake)
    assert len(bodies) == 3 and all(len(part) <= 1000 for part in bodies)
    assert bodies[0].startswith("Hello see our page (https://example.com/a_b_c)")
    assert {(item["From"], item["To"]) for item in fake} == {(NUMBER, CUSTOMER)}
    call = ctx.gemini.calls[0]
    assert "under 300 characters" in str(call["system_instruction"])
    offered = {spec.name for spec in call["declarations"]}
    assert offered and "send_sms" not in offered

    await _post(client, ctx, "SM2", "And prices?")
    await _drain(factory, ctx)
    assert await _count(factory, Conversation) == 1
    async with factory() as session:
        conversation = await session.scalar(select(Conversation))
        assert (conversation.channel, conversation.channel_address, conversation.user_id) == ("sms", CUSTOMER, None)


@pytest.mark.parametrize("word", ["STOP", "unsubscribe", "הסר"])
async def test_stop_and_start(api, fake, word):
    client, factory, ctx, _saved = await _connected(api, text_response("Back"))
    await _post(client, ctx, "SM1", word)
    await _post(client, ctx, "SM2", word)
    await _post(client, ctx, "SM3", "are you there?")
    await _drain(factory, ctx)
    assert len(fake) == 1 and "START" in fake[0]["Body"] and not ctx.gemini.calls
    async with factory() as session:
        with pytest.raises(RuntimeError, match="opted out"):
            await sms_chat.send_sms(session, ctx.settings, "acme_test", CUSTOMER, "hello")
    assert len(fake) == 1
    await _post(client, ctx, "SM4", "start")
    await _post(client, ctx, "SM5", "hello again")
    await _drain(factory, ctx)
    assert _bodies(fake)[1:] == [sms_chat.STARTED, "Back"]


async def test_inbound_rate_limit_never_drops_stop(api, fake):
    client, factory, ctx, _saved = await _connected(api)
    for number in range(25):
        assert (await _post(client, ctx, f"SM{number}")).status_code == 200
    assert await _count(factory, Job, Job.kind.in_(CHAT_KINDS)) == 20
    await _post(client, ctx, "SMstop", "STOP")
    assert await _count(factory, Job, Job.kind.in_(CHAT_KINDS)) == 21


async def test_handoff_staff_reply_and_notice_go_out_as_sms(api, fake):
    client, factory, ctx, _saved = await _connected(api)
    await _post(client, ctx, "SM1", "I want to talk to a human")
    await _drain(factory, ctx)
    async with factory() as session:
        conversation = await session.scalar(select(Conversation))
        assert conversation.handled_by == "human"
        staff = {"X-Staff-Session": await open_staff_session(session, user_id="dana", customer_id="acme_test", platform_admin=False)}
    url = f"/conversations/{conversation.id}/reply"
    assert (await client.post(url, json={"text": "Dana here"}, headers=staff)).status_code == 200
    await _drain(factory, ctx)
    assert _bodies(fake)[-1] == "Dana here"
    async with factory() as session:
        await push_external(await session.get(Conversation, conversation.id), "Reminder", session=session, settings=ctx.settings)
    assert _bodies(fake)[-1] == "Reminder"
    await _post(client, ctx, "SM2", "STOP")
    await _drain(factory, ctx)
    assert (await client.post(url, json={"text": "Still there?"}, headers=staff)).status_code == 409


async def test_usage_limit_gives_the_visitor_message(api, fake, monkeypatch):
    client, factory, ctx, _saved = await _connected(api)

    async def full(*_args):
        return True

    monkeypatch.setattr("app.core.usage_limit.blocked", full)
    await _post(client, ctx, "SM1", "price?")
    await _drain(factory, ctx)
    assert "unavailable right now" in _bodies(fake)[0] and not ctx.gemini.calls


async def _ask(factory, ctx, *replies, user_id: str | None = "dana"):
    """One chat message to the staff agent. Returns the model calls."""
    gemini = FakeGemini(list(replies))
    async with factory() as session:
        await run_agent(
            session=session, agent=ctx.agents[AGENT], settings=ctx.settings, registry=ctx.registry, gemini=gemini,
            agents=ctx.agents, customer_id="acme_test", conversation_id=None, user_id=user_id,
            message="text the customer", task=None, context={}, trigger="chat",
        )
    return gemini.calls


def _send(to: str = CUSTOMER, message: str = "Your order is ready"):
    return call_response("send_sms", {"to": to, "message": message}), text_response("ok")


def _offered(calls) -> set[str]:
    return {spec.name for spec in calls[0]["declarations"]}


async def test_send_sms_is_offered_to_staff_only(api, fake):
    _client, factory, ctx, _saved = await _connected(api)
    assert "send_sms" in _offered(await _ask(factory, ctx, text_response("ok")))
    assert "send_sms" not in _offered(await _ask(factory, ctx, text_response("ok"), user_id=None))
    async with factory() as session:
        await session.delete(await session.scalar(select(TwilioConnection)))
        await session.commit()
    assert "send_sms" not in _offered(await _ask(factory, ctx, text_response("ok")))


async def test_send_sms_waits_for_approval_even_with_an_auto_default(api, fake):
    _client, factory, ctx, _saved = await _connected(api)
    async with factory() as session:
        config = await session.get(CustomerConfig, "acme_test") or CustomerConfig(customer_id="acme_test")
        config.write_policy = {"default": "auto"}
        session.add(config)
        await session.commit()
    await _ask(factory, ctx, *_send())
    assert fake == []
    async with factory() as session:
        approval = await session.scalar(select(Approval))
        assert approval.action == "send_sms" and "Your order is ready" in approval.summary
        done = await execute_approval(
            session, approval, decided_by="dana", registry=ctx.registry, settings=ctx.settings, gemini=ctx.gemini, agents=ctx.agents
        )
        assert done.status == "executed", done.result
        record = await session.scalar(select(ChangeRecord))
        assert (record.tool, record.path, record.reversible) == ("send_sms", CUSTOMER, False)
    assert _bodies(fake) == ["Your order is ready"]


async def test_send_sms_auto_rule_opt_out_and_hourly_limit(api, fake):
    _client, factory, ctx, _saved = await _connected(api)
    async with factory() as session:
        config = await session.get(CustomerConfig, "acme_test") or CustomerConfig(customer_id="acme_test")
        config.write_policy = {"rules": [{"match": {"tool": "send_sms"}, "decision": "auto"}]}
        session.add(config)
        session.add(SmsOptOut(company_id="acme_test", phone="+972509999999"))
        await session.commit()
    await _ask(factory, ctx, *_send())
    assert _bodies(fake) == ["Your order is ready"]
    assert await _count(factory, Approval) == 0 and await _count(factory, ChangeRecord) == 1

    calls = await _ask(factory, ctx, *_send("+972 50-999-9999"))
    assert "opted out" in str(calls[-1]["contents"])
    assert len(fake) == 1 and await _count(factory, Approval) == 0

    async with factory() as session:
        first = await session.scalar(select(ChangeRecord))
        copy = {"company_id": first.company_id, "conversation_id": first.conversation_id, "tool": "send_sms"}
        session.add_all([ChangeRecord(**copy) for _ in range(19)])
        await session.commit()
    calls = await _ask(factory, ctx, *_send())
    assert "limit of 20" in str(calls[-1]["contents"]) and len(fake) == 1
    async with factory() as session:
        for record in (await session.execute(select(ChangeRecord))).scalars():
            record.created_at = utcnow() - timedelta(hours=2)
        await session.commit()
    await _ask(factory, ctx, *_send())
    assert len(fake) == 2
