"""A decided approval resumes the agent, which answers and can carry on."""

from __future__ import annotations

from sqlalchemy import select

from app.core.runner import run_agent
from app.db.models import Approval, Job, Message, User
from app.db.repositories import save_customer, sync_agents
from app.queue.handlers import WorkerContext, dispatch
from app.queue.jobs import EXECUTE_APPROVAL, RESUME_RUN
from app.staff.sessions import open_staff_session
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_mcp import _added, fake  # noqa: F401
from tests.test_runner import agent_with

ASK = {"action": "refund", "summary": "Refund order 7", "payload": {"order": 7}}


async def _decide(api, factory, verdict: str, first: str, args: dict, follow_up: list):
    """Ask for a write in a staff chat, decide it over HTTP, then run the queued jobs."""
    client, application = api
    agent = agent_with("request_approval") if first == "request_approval" else agent_with()
    settings, registry = application.state.settings, application.state.registry
    async with factory() as session:
        done = await run_agent(
            session=session, agent=agent, settings=settings, registry=registry,
            gemini=FakeGemini([call_response(first, args, "a1"), text_response("Waiting.")]), agents={},
            customer_id="acme_test", conversation_id=None, user_id="dana", message="Go", task=None, context=None, trigger="chat",
        )
        dana = {"X-Staff-Session": await open_staff_session(session, user_id="dana", customer_id="acme_test", platform_admin=False)}
    gemini = FakeGemini(follow_up)
    ctx = WorkerContext(settings=settings, registry=registry, gemini=gemini, agents={agent.name: agent}, worker_id="test")
    body = {"edits": {}} if verdict == "approve" else {"reason": "too much"}
    decided = await client.post(f"/staff/approvals/{done.pending_approvals[0]}/{verdict}", json=body, headers=dana)
    assert decided.status_code == 200, decided.text
    async with factory() as session:
        for kind in (EXECUTE_APPROVAL, RESUME_RUN):
            for job in list(await session.scalars(select(Job).where(Job.kind == kind))):
                await dispatch(session, job, ctx)
        rows = list(await session.scalars(select(Message).where(Message.conversation_id == done.conversation_id).order_by(Message.seq)))
    return gemini, rows


def _replies(rows) -> list[str]:
    return [row.content.get("text") for row in rows if row.role == "model" and row.type == "text"]


async def _factory(api):
    _client, application = api
    factory = application.state.session_factory
    async with factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=["office-assistant"], sources=[])
        session.add(User(id="dana", customer_id="acme_test", name="Dana", role="admin", allowed_agents=[]))
        await session.commit()
    return factory


async def test_an_approval_resumes_with_a_reply(api):
    factory = await _factory(api)
    gemini, rows = await _decide(api, factory, "approve", "request_approval", ASK, [text_response("The refund is recorded.")])
    assert "The refund is recorded." in _replies(rows)
    [hidden] = [row for row in rows if row.content.get("internal")]
    assert hidden.type == "event" and "acknowledged" in hidden.content["text"]
    assert "acknowledged" in str(gemini.calls[0]["contents"])


async def test_a_rejection_resumes_with_a_reply(api):
    factory = await _factory(api)
    gemini, rows = await _decide(api, factory, "reject", "request_approval", ASK, [text_response("I did not refund it.")])
    assert "I did not refund it." in _replies(rows)
    assert "The user rejected refund" in str(gemini.calls[0]["contents"])
    assert "too much" in str(gemini.calls[0]["contents"])


async def test_the_follow_up_can_call_a_connected_tool_under_the_write_policy(api, fake):  # noqa: F811
    _client, _application, factory, _saved = await _added(api)
    follow_up = [
        call_response("crm__lookup", {"contact_id": 7}, "f1"),
        call_response("crm__delete", {"contact_id": 8}, "f2"),
        text_response("Deleted 7; Noa found; deleting 8 waits."),
    ]
    gemini, rows = await _decide(api, factory, "approve", "crm__delete", {"contact_id": 7}, follow_up)
    assert fake.deleted == [7]
    assert {"crm__lookup", "crm__delete"} <= {spec.name for spec in gemini.calls[0]["declarations"]}
    assert "Deleted 7; Noa found; deleting 8 waits." in _replies(rows)
    results = {row.content["id"]: row.content["result"] for row in rows if row.type == "function_response"}
    assert results["f1"]["output"] == "contact 7: Noa" and results["f2"]["status"] == "pending_approval"
    async with factory() as session:
        assert len(list(await session.scalars(select(Approval).where(Approval.status == "pending")))) == 1
