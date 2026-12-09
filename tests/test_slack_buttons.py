"""Approve, reject, accept and revert from Slack, with the same checks as the staff app. Fake Slack API."""

from __future__ import annotations

import json
import time
from urllib.parse import urlencode

import pytest
from sqlalchemy import select

from app.channels import slack
from app.db.models import Approval, ChangeRecord, CustomerConfig, Message, SlackCard, User
from app.db.repositories import save_customer, sync_agents
from app.staff.sessions import open_staff_session
from app.worker import build_context, run_chat_job, run_once
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_change_decisions import CREATE, RULES
from tests.test_onboarding import _session
from tests.test_slack import AGENT, ROOT, SECRET, TEAM, _event, _headers, _install, _send
from tests.test_write_policy import UPDATE, WRITE_PATHS, _api_agent, backend  # noqa: F401

PRESS = "/public/slack/interactions"
EMAILS = {"U1": "dana@acme.example", "U2": "boss@acme.example", "U3": "stranger@else.example"}


@pytest.fixture
def calls(monkeypatch):
    made: list[tuple[str, dict]] = []

    async def fake(method, token="", data=None):
        made.append((method, data or {}))
        if method == "oauth.v2.access":
            return {"ok": True, "access_token": "xoxb-1", "bot_user_id": "UBOT", "team": {"id": TEAM, "name": "Acme"}}
        if method == "users.info":
            return {"ok": True, "user": {"profile": {"email": EMAILS.get(data["user"], "")}}}
        return {"ok": True, "ts": f"900.{len(made)}"}

    monkeypatch.setattr(slack, "call", fake)
    return made


async def _setup(api, policy: str):
    """dana (staff) asks from Slack; boss is an admin. policy: every write waits for approval, or runs."""
    client, application = api
    settings = application.state.settings
    settings.slack_client_id, settings.slack_client_secret, settings.slack_signing_secret = "cid", "csecret", SECRET
    async with application.state.session_factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=[AGENT], sources=[])
        session.add(CustomerConfig(
            customer_id="acme_test", write_policy={"default": policy, "rules": RULES if policy == "auto" else []},
            company_api_write_paths=WRITE_PATHS, company_api_paths=["/leads"],
        ))
        for user_id, role in (("dana", "staff"), ("boss", "admin")):
            session.add(User(id=user_id, customer_id="acme_test", name=user_id.title(), role=role,
                             email=f"{user_id}@acme.example", allowed_agents=[]))
        await session.commit()
    ROOT.update(await _session(application, "root", "platform_admin", None))
    assert (await _install(client)).status_code == 200
    application.state.agents[AGENT] = _api_agent()
    return client, application


async def _work(application, *replies) -> None:
    """Run the queued jobs of both worker loops until none are left."""
    ctx = build_context(application.state.settings)
    ctx.agents[AGENT] = _api_agent()
    ctx.gemini = FakeGemini(list(replies))
    factory = application.state.session_factory
    while await run_chat_job(factory, ctx) or await run_once(factory, ctx):
        pass


async def _ask(client, application, *writes: dict, text: str = "Do it") -> None:
    await _send(client, _event("1.1", text))
    made = [call_response("company_api_request", args, f"w{index}") for index, args in enumerate(writes)]
    await _work(application, *made, text_response("Asked."))


async def _press(client, action: str, ref_id: str, user: str = "U2", at: str = "5.1", secret: str = SECRET,
                 when: int | None = None):
    payload = {
        "type": "block_actions", "team": {"id": TEAM}, "user": {"id": user}, "channel": {"id": "D1"},
        "message": {"ts": "900.1", "thread_ts": "1.1"}, "actions": [{"action_id": action, "value": ref_id, "action_ts": at}],
    }
    body = urlencode({"payload": json.dumps(payload)}).encode()
    headers = {**_headers(body, secret=secret, at=when), "Content-Type": "application/x-www-form-urlencoded"}
    return await client.post(PRESS, content=body, headers=headers)


def _sent(calls, method: str) -> list[dict]:
    return [data for name, data in calls if name == method]


def _buttons(data: dict) -> list[str]:
    blocks = json.loads(data["blocks"])
    return [item["action_id"] for block in blocks if block["type"] == "actions" for item in block["elements"]]


async def _one(application, model):
    async with application.state.session_factory() as session:
        return (await session.scalars(select(model))).one()


async def _web(application, user_id: str = "boss") -> dict:
    async with application.state.session_factory() as session:
        token = await open_staff_session(session, user_id=user_id, customer_id="acme_test", platform_admin=False)
    return {"X-Staff-Session": token}


async def test_signature_is_checked(api, calls):
    client, _application = await _setup(api, "approve")
    assert (await _press(client, "approve", "x")).status_code == 200
    assert (await _press(client, "approve", "x", secret="wrong")).status_code == 401
    assert (await _press(client, "approve", "x", when=int(time.time()) - 301)).status_code == 401


async def test_approve_resumes_and_replies_in_the_thread(api, backend, calls):
    client, application = await _setup(api, "approve")
    await _ask(client, application, UPDATE)
    card = await _one(application, SlackCard)
    posted = _sent(calls, "chat.postMessage")[-1]
    assert posted["thread_ts"] == "1.1" and _buttons(posted) == ["approve", "reject"]
    assert f"/app/chat?conversation={card.conversation_id}" in posted["blocks"]
    assert backend.writes == []

    await _press(client, "approve", card.ref_id)
    await _work(application, text_response("The lead is updated."))
    assert (await _one(application, Approval)).status == "executed"
    assert backend.lead["status"] == "contacted"
    updates = [data for data in _sent(calls, "chat.update") if data["ts"] == card.ts]
    assert updates and _buttons(updates[-1]) == [] and "Approved by Boss" in updates[-1]["blocks"]
    texts = [data["text"] for data in _sent(calls, "chat.postMessage")]
    assert "The lead is updated." in texts
    assert not [text for text in texts if "Status:" in text]  # the card says it, not a second message


async def test_reject_from_slack(api, backend, calls):
    client, application = await _setup(api, "approve")
    await _ask(client, application, UPDATE)
    card = await _one(application, SlackCard)
    await _press(client, "reject", card.ref_id)
    await _work(application, text_response("I did not change it."))
    assert (await _one(application, Approval)).status == "rejected" and backend.writes == []
    assert "Rejected by Boss" in _sent(calls, "chat.update")[-1]["blocks"]
    assert _sent(calls, "chat.postMessage")[-1]["text"] == "I did not change it."


async def test_an_unlinked_or_unauthorized_user_is_refused(api, backend, calls):
    client, application = await _setup(api, "approve")
    await _ask(client, application, UPDATE)
    card = await _one(application, SlackCard)
    await _press(client, "approve", card.ref_id, user="U1", at="5.1")  # staff may not approve
    await _press(client, "reject", card.ref_id, user="U3", at="5.2")  # no staff account
    await _work(application)
    whispers = _sent(calls, "chat.postEphemeral")
    assert sorted((item["user"], item["text"]) for item in whispers) == [
        ("U1", "You can't decide this."), ("U3", "You can't decide this.")]
    assert (await _one(application, Approval)).status == "pending" and backend.writes == []


async def test_a_second_press_does_nothing(api, backend, calls):
    client, application = await _setup(api, "approve")
    await _ask(client, application, UPDATE, text="עדכן את הליד")
    card = await _one(application, SlackCard)
    await _press(client, "approve", card.ref_id, at="5.1")
    await _press(client, "approve", card.ref_id, at="5.2")
    await _work(application, text_response("Done."))
    assert len(backend.writes) == 1
    assert [item["text"] for item in _sent(calls, "chat.postEphemeral")] == ["כבר התקבלה החלטה על כך."]


async def test_a_staff_app_decision_updates_the_slack_message(api, backend, calls):
    client, application = await _setup(api, "approve")
    await _ask(client, application, UPDATE)
    card = await _one(application, SlackCard)
    headers = await _web(application)
    done = await client.post(f"/staff/approvals/{card.ref_id}/reject", headers=headers, json={"reason": "no"})
    assert done.status_code == 200
    await _work(application, text_response("Not done."))
    update = _sent(calls, "chat.update")[-1]
    assert update["ts"] == card.ts and _buttons(update) == [] and "Rejected by Boss" in update["blocks"]
    await _press(client, "approve", card.ref_id)
    await _work(application)
    assert _sent(calls, "chat.postEphemeral")[-1]["text"] == "This was already decided."
    assert backend.writes == []


async def test_changes_are_rejected_from_slack_with_each_outcome(api, backend, calls):
    client, application = await _setup(api, "auto")
    await _ask(client, application, CREATE, {"method": "DELETE", "path": "/leads/7"})
    card = await _one(application, SlackCard)
    assert _buttons(_sent(calls, "chat.postMessage")[-1]) == ["accept", "revert"]
    await _press(client, "revert", card.ref_id, user="U1")  # the owner of the chat may decide, as in the app
    await _work(application)
    update = _sent(calls, "chat.update")[-1]
    assert _buttons(update) == [] and "*reverted*" in update["blocks"] and "can't be undone" in update["blocks"]
    assert "Rejected by Dana" in update["blocks"]
    assert ("DELETE", "/leads/213") in backend.writes
    writes = list(backend.writes)
    await _press(client, "revert", card.ref_id, at="5.9")
    await _work(application)
    assert backend.writes == writes
    assert _sent(calls, "chat.postEphemeral")[-1]["text"] == "This was already decided."


async def test_changes_are_accepted_from_slack_and_not_decided_again(api, backend, calls):
    client, application = await _setup(api, "auto")
    await _ask(client, application, UPDATE)
    card = await _one(application, SlackCard)
    await _press(client, "accept", card.ref_id)
    await _work(application)
    assert (await _one(application, ChangeRecord)).status == "accepted"
    assert "Accepted by Boss" in _sent(calls, "chat.update")[-1]["blocks"]
    async with application.state.session_factory() as session:
        assert (await session.get(Message, card.ref_id)).deciding_at is None
    again = await client.post(f"/staff/changes/{card.ref_id}/reject", headers=await _web(application))
    assert again.status_code == 409


async def test_a_staff_app_changes_decision_updates_the_slack_message(api, backend, calls):
    client, application = await _setup(api, "auto")
    await _ask(client, application, UPDATE)
    card = await _one(application, SlackCard)
    done = await client.post(f"/staff/changes/{card.ref_id}/accept", headers=await _web(application))
    assert done.status_code == 200
    await _work(application)
    update = _sent(calls, "chat.update")[-1]
    assert update["ts"] == card.ts and _buttons(update) == []
