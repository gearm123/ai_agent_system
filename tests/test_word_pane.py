"""Word client tools run in the task pane (a fake one here), and the emailed 6-digit sign-in code."""

from __future__ import annotations

import asyncio
import re
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.core import client_actions
from app.db.models import Approval, ChangeRecord, ClientAction, CustomerConfig, Job, StaffLoginToken, User, utcnow
from app.db.repositories import save_customer, sync_agents
from app.security.crypto import decrypt_text
from app.staff.sessions import open_staff_session
from tests.fakes import FakeGemini, call_response, text_response

pytestmark = pytest.mark.asyncio

AGENT = "office-assistant"
WORD = {"host": "Word", "tracking": True, "comments": True, "document": "https://x/Offer.docx"}
AUTO = {"rules": [{"match": {"tool": name}, "decision": "auto"} for name in ("word_insert", "word_replace", "word_comment")]}
REPLACE = {"text": "Net 30 days", "target": "search", "search": "Net 60 days"}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(client_actions, "POLL_SECONDS", 0.02)


async def _setup(application, policy=None) -> dict:
    """A company with one admin signed in from a task pane. Returns the pane's headers."""
    async with application.state.session_factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=[AGENT], sources=[])
        config = await session.get(CustomerConfig, "acme_test")
        if config is None:
            config = CustomerConfig(customer_id="acme_test")
            session.add(config)
        config.write_policy = policy
        session.add(User(id="eve", customer_id="acme_test", name="Eve", role="admin", email="eve@example.com", active=True, allowed_agents=[]))
        await session.commit()
        return {"X-Staff-Session": await _session(session)}


async def _session(session, embedded=False) -> str:
    return await open_staff_session(session, user_id="eve", customer_id="acme_test", platform_admin=False, embedded=embedded)


async def _chat(client, headers) -> str:
    return (await client.post("/staff/conversations", headers=headers, json={"agent_name": AGENT})).json()["id"]


async def _send(client, headers, chat, word=WORD, message="please edit"):
    body = {"agent_name": AGENT, "message": message, **({"client": word} if word else {})}
    response = await client.post(f"/staff/conversations/{chat}/messages", headers=headers, json=body)
    assert response.status_code == 200, response.text
    return response.json()


async def _poll(client, headers, chat) -> dict:
    return (await client.get(f"/staff/conversations/{chat}/messages", headers=headers)).json()


async def _next_action(client, headers, chat) -> dict:
    for _ in range(500):
        actions = (await _poll(client, headers, chat)).get("client_actions")
        if actions:
            return actions[0]
        await asyncio.sleep(0.01)
    raise AssertionError("the pane was never asked")


async def _answer(client, headers, action, result):
    return await client.post(f"/addin/actions/{action['id']}/result", headers=headers, json={"result": result})


async def _run(client, headers, chat, answers, word=WORD):
    """Send a message while a fake pane answers each action with the next of ``answers``."""
    running = asyncio.create_task(_send(client, headers, chat, word))
    asked = []
    for result in answers:
        action = await _next_action(client, headers, chat)
        asked.append(action)
        assert (await _answer(client, headers, action, result)).status_code == 200
    return await running, asked


def _tool_result(gemini) -> str:
    """The function response the model was given last."""
    return str(gemini.calls[-1]["contents"])


def _offered(gemini) -> set[str]:
    return {spec.name for spec in gemini.calls[0]["declarations"] if spec.name.startswith("word_")}


async def _all(application, model):
    async with application.state.session_factory() as session:
        return list((await session.execute(select(model))).scalars())


PANE_TOOLS = {"word_read", "word_insert", "word_replace", "word_comment"}


async def test_the_run_pauses_for_the_pane_and_resumes_with_its_answer(api):
    client, application = api
    headers = await _setup(application)
    chat = await _chat(client, headers)
    gemini = application.state.gemini = FakeGemini([call_response("word_read", {}), text_response("It is an offer.")])
    paragraphs = [{"n": 1, "text": "Payment terms. " * 200}]
    done, asked = await _run(client, headers, chat, [{"title": "Offer", "total_paragraphs": 1, "paragraphs": paragraphs}])
    assert done["reply"] == "It is an offer."
    assert asked[0]["tool"] == "word_read" and asked[0]["args"]["limit"] == 50
    # A long paragraph reaches the model whole: it is read in order to be edited.
    read = gemini.calls[-1]["contents"][-1].parts[0].function_response.response
    assert read["paragraphs"][0]["text"] == paragraphs[0]["text"]
    assert _offered(gemini) >= PANE_TOOLS
    assert "tracked change" in gemini.calls[0]["system_instruction"]
    # Nothing of the document stays on the action.
    rows = await _all(application, ClientAction)
    assert [(row.status, row.args, row.result) for row in rows] == [("answered", {}, None)]


async def test_no_answer_is_an_error_and_the_run_goes_on(api, monkeypatch):
    client, application = api
    monkeypatch.setattr(client_actions, "WAIT_SECONDS", 0.1)
    headers = await _setup(application)
    chat = await _chat(client, headers)
    gemini = application.state.gemini = FakeGemini([call_response("word_read", {}), text_response("The pane is closed.")])
    done = await _send(client, headers, chat)
    assert done["reply"] == "The pane is closed." and "did not answer" in _tool_result(gemini)
    (row,) = await _all(application, ClientAction)
    assert row.status == "expired"
    late = await _answer(client, headers, {"id": row.id}, {"title": "late"})
    assert late.status_code == 409


async def test_only_the_pane_that_started_the_run_answers_and_once(api):
    client, application = api
    headers = await _setup(application)
    async with application.state.session_factory() as session:
        other = {"X-Staff-Session": await _session(session)}
    chat = await _chat(client, headers)
    application.state.gemini = FakeGemini([call_response("word_read", {}), text_response("Read.")])
    running = asyncio.create_task(_send(client, headers, chat))
    action = await _next_action(client, headers, chat)
    assert (await _poll(client, other, chat)).get("client_actions") == []
    assert (await _answer(client, other, action, {"title": "x"})).status_code == 404
    assert (await _answer(client, headers, action, {"title": "x"})).status_code == 200
    assert (await _answer(client, headers, action, {"title": "y"})).status_code == 409
    await running


async def test_a_result_over_the_size_limit_is_replaced_by_an_error(api):
    client, application = api
    headers = await _setup(application)
    chat = await _chat(client, headers)
    gemini = application.state.gemini = FakeGemini([call_response("word_read", {}), text_response("Too big.")])
    await _run(client, headers, chat, [{"selection": "x" * (client_actions.MAX_RESULT_CHARS + 1)}])
    assert "too large" in _tool_result(gemini) and "xxxxxxxxxx" not in _tool_result(gemini)


@pytest.mark.parametrize("who", ["no client", "excel", "cookie", "embed"])
async def test_word_tools_are_only_offered_from_a_word_pane(api, who):
    client, application = api
    headers = await _setup(application)
    word = WORD
    if who == "no client":
        word = None
    elif who == "excel":
        word = {**WORD, "host": "Excel"}
    elif who == "embed":
        async with application.state.session_factory() as session:
            headers = {"X-Staff-Session": await _session(session, embedded=True)}
    elif who == "cookie":  # the staff app, even if it claimed to be a pane
        client.cookies.set("staff_session", headers["X-Staff-Session"])
        client.cookies.set("staff_csrf", "c" * 32)
        headers = {"X-CSRF-Token": "c" * 32}
    chat = await _chat(client, headers)
    gemini = application.state.gemini = FakeGemini([text_response("Hello.")])
    await _send(client, headers, chat, word)
    assert not _offered(gemini) & PANE_TOOLS
    polled = await _poll(client, headers, chat)
    assert ("client_actions" in polled) == (who in {"no client", "excel"})


async def test_replace_of_text_that_is_not_there_changes_nothing(api):
    client, application = api
    headers = await _setup(application, AUTO)
    chat = await _chat(client, headers)
    gemini = application.state.gemini = FakeGemini([call_response("word_replace", REPLACE), text_response("Not there.")])
    await _run(client, headers, chat, [{"error": "That text was not found in the document. Nothing was changed."}])
    assert "was not found" in _tool_result(gemini)
    assert await _all(application, ChangeRecord) == [] and await _all(application, Approval) == []


async def test_an_allowed_edit_is_tracked_and_recorded(api):
    client, application = api
    headers = await _setup(application, AUTO)
    chat = await _chat(client, headers)
    application.state.gemini = FakeGemini([call_response("word_replace", REPLACE), text_response("Review it.")])
    _done, asked = await _run(client, headers, chat, [{"applied": True, "tracked": True, "title": "Offer"}])
    assert asked[0]["tool"] == "word_replace" and asked[0]["args"]["track_changes"] is True
    (change,) = await _all(application, ChangeRecord)
    assert change.tool == "word_replace" and not change.reversible and change.status == "applied"
    assert change.path.startswith("Offer") and change.after["note"] == "review in Word (Track Changes)"
    posted = [m for m in (await _poll(client, headers, chat))["messages"] if m["type"] == "changes"]
    assert "review in Word (Track Changes)" in posted[0]["content"]["items"][0]["summary"]


async def test_without_the_track_changes_api_the_edit_is_refused(api):
    client, application = api
    headers = await _setup(application, AUTO)
    chat = await _chat(client, headers)
    gemini = application.state.gemini = FakeGemini([call_response("word_replace", REPLACE), text_response("Cannot.")])
    await _send(client, headers, chat, {**WORD, "tracking": False})
    assert "cannot switch Track Changes on" in _tool_result(gemini)
    assert await _all(application, ClientAction) == [] and await _all(application, ChangeRecord) == []


async def test_an_edit_that_needs_approval_is_applied_by_the_pane_after_it(api):
    client, application = api
    headers = await _setup(application, {"rules": [{"match": {"tool": "word_replace"}, "decision": "approve"}]})
    chat = await _chat(client, headers)
    application.state.gemini = FakeGemini([call_response("word_replace", REPLACE), text_response("Waiting.")])
    done, asked = await _run(client, headers, chat, [{"found": True, "current": "Net 60 days", "title": "Offer"}])
    assert asked[0]["tool"] == "word_probe" and "track_changes" not in asked[0]["args"]
    (approval_id,) = done["pending_approvals"]
    polled = await _poll(client, headers, chat)
    assert polled["ready_edits"] == [] and polled["approvals"][0]["can_decide"]
    assert "Net 60 days" in polled["approvals"][0]["summary"] and "Net 30 days" in polled["approvals"][0]["summary"]
    start = f"/addin/approvals/{approval_id}/start"
    assert (await client.post(start, headers=headers, json={"document": WORD["document"]})).status_code == 409  # not approved
    assert (await client.post(f"/staff/approvals/{approval_id}/approve", headers=headers, json={"edits": {}})).status_code == 200

    # The server's executor leaves it for the pane.
    from app.core.approvals import execute_approval

    async with application.state.session_factory() as session:
        row = await session.get(Approval, approval_id)
        await execute_approval(
            session, row, decided_by="eve", registry=application.state.registry,
            settings=application.state.settings, gemini=None, agents=application.state.agents,
        )
        assert row.status == "approved"

    assert (await _poll(client, headers, chat))["ready_edits"] == [approval_id]
    assert (await client.post(start, headers=headers, json={"document": "https://x/Other.docx"})).status_code == 409
    action = (await client.post(start, headers=headers, json={"document": WORD["document"]})).json()
    assert action["args"]["track_changes"] is True and action["args"]["_expect"] == "Net 60 days"
    assert (await client.post(start, headers=headers, json={"document": WORD["document"]})).status_code == 409  # once
    assert (await _answer(client, headers, action, {"applied": True, "tracked": True, "title": "Offer"})).status_code == 200
    (approval,) = await _all(application, Approval)
    assert approval.status == "executed"
    (change,) = await _all(application, ChangeRecord)
    assert change.tool == "word_replace" and not change.reversible
    assert (await _answer(client, headers, action, {"applied": True})).status_code == 409


@pytest.mark.parametrize("tool, args", [
    ("word_replace", REPLACE),
    ("word_insert", {"text": "Hi", "position": "selection"}),
    ("word_comment", {"text": "Check this"}),
])
async def test_word_edits_run_without_approval_by_default(api, tool, args):
    client, application = api
    headers = await _setup(application)
    chat = await _chat(client, headers)
    application.state.gemini = FakeGemini([call_response(tool, args), text_response("Done.")])
    _done, asked = await _run(client, headers, chat, [{"applied": True, "title": "Offer"}])
    assert asked[0]["tool"] == tool
    assert await _all(application, Approval) == [] and len(await _all(application, ChangeRecord)) == 1


async def test_a_blocked_edit_never_reaches_the_pane(api):
    client, application = api
    headers = await _setup(application, {"rules": [{"match": {"tool": "word_replace"}, "decision": "block"}]})
    chat = await _chat(client, headers)
    application.state.gemini = FakeGemini([call_response("word_replace", REPLACE), text_response("Not allowed.")])
    await _send(client, headers, chat)
    assert await _all(application, ClientAction) == []


# ---- the 6-digit sign-in code


async def _email_code(client, application, email="eve@example.com") -> tuple[str, str]:
    """Ask for the sign-in email and read the code from the queued message."""
    application.state.settings.smtp_host = "smtp.example.com"
    application.state.settings.smtp_from = "app@example.com"
    assert (await client.post("/auth/email", json={"email": email})).json() == {"status": "sent"}
    jobs = [job for job in await _all(application, Job) if "body" in (job.payload or {})]
    body = decrypt_text(application.state.settings, max(jobs, key=lambda job: job.created_at).payload["body"])
    return re.search(r"minutes\): (\d{6})", body).group(1), body


def _wrong(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


async def test_the_emailed_code_signs_in_once_and_the_link_still_works(api):
    client, application = api
    await _setup(application)
    code, body = await _email_code(client, application)
    assert (await client.post("/auth/code", json={"email": "eve@example.com", "code": _wrong(code)})).status_code == 401
    assert (await client.post("/auth/code", json={"email": "other@example.com", "code": code})).status_code == 401
    signed = await client.post("/auth/code", json={"email": "Eve@example.com", "code": f" {code[:3]} {code[3:]}"})
    assert signed.status_code == 200 and signed.json()["status"] == "signed_in" and "staff_session" in signed.cookies
    client.cookies.clear()
    assert (await client.post("/auth/code", json={"email": "eve@example.com", "code": code})).status_code == 401
    link = re.search(r"token=(\S+)", body).group(1)
    assert (await client.post("/auth/consume", json={"token": link})).json()["status"] == "signed_in"


async def test_the_code_expires(api):
    client, application = api
    await _setup(application)
    code, _body = await _email_code(client, application)
    async with application.state.session_factory() as session:
        await session.execute(
            update(StaffLoginToken).where(StaffLoginToken.purpose == "code").values(expires_at=utcnow() - timedelta(seconds=1))
        )
        await session.commit()
    assert (await client.post("/auth/code", json={"email": "eve@example.com", "code": code})).status_code == 401


async def test_code_guesses_are_rate_limited(api):
    client, application = api
    await _setup(application)
    code, _body = await _email_code(client, application)
    for _ in range(5):
        guess = await client.post("/auth/code", json={"email": "eve@example.com", "code": _wrong(code)})
        assert guess.status_code == 401
    assert (await client.post("/auth/code", json={"email": "eve@example.com", "code": code})).status_code == 429
