import pytest
from sqlalchemy import select

from app.core.registry import Registry
from app.core.runner import run_agent
from app.core.types import AgentConfig, AgentPermissions
from app.db.models import Message
from app.tools.utilities import register as register_utilities
from tests.conftest import make_settings
from tests.fakes import FakeGemini, call_response, text_response

pytestmark = pytest.mark.parents("plant")


def agent_with(*tools: str, max_steps: int = 4) -> AgentConfig:
    return AgentConfig(
        name="office-assistant",
        title="Office",
        description="Test",
        model="fake",
        instructions="You are a test agent for {company_name}. {company_description}.",
        tools=list(tools),
        max_steps=max_steps,
        memory_enabled=False,
        temperature=0,
        permissions=AgentPermissions(),
    )


def registry_with_clock() -> Registry:
    registry = Registry()
    register_utilities(registry)
    return registry


@pytest.mark.asyncio
async def test_runner_saves_the_user_message_then_uses_the_tool(session):
    settings = make_settings()
    registry = registry_with_clock()
    seen = {"checked": False}

    async def on_generate(fake: FakeGemini) -> None:
        if seen["checked"]:
            return
        result = await session.execute(select(Message).order_by(Message.seq))
        rows = list(result.scalars().all())
        assert rows[0].role == "user"
        assert rows[0].content["text"] == "What time is it?"
        seen["checked"] = True

    gemini = FakeGemini(
        [
            call_response("get_current_datetime", {}, "t1"),
            text_response("It is the time the tool returned."),
        ],
        on_generate=on_generate,
    )
    result = await run_agent(
        session=session,
        agent=agent_with("get_current_datetime"),
        settings=settings,
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="What time is it?",
        task=None,
        context=None,
        trigger="chat",
    )
    assert seen["checked"]
    assert result.status == "completed"
    assert "time" in result.reply.lower()
    assert result.steps[0].name == "get_current_datetime"
    assert gemini.calls[0]["declarations"][0].name == "get_current_datetime"


@pytest.mark.asyncio
async def test_runner_rejects_a_tool_the_agent_does_not_have(session):
    settings = make_settings()
    registry = registry_with_clock()
    called = {"email": False}

    async def email_send(ctx, **kwargs):
        called["email"] = True
        return {"status": "sent"}

    from app.core.registry import ToolSpec

    registry.register(
        ToolSpec(
            name="email_send",
            description="send",
            parameters={"type": "object", "properties": {"to": {"type": "string"}}, "required": ["to"]},
            implementation=email_send,
            side_effect=True,
        )
    )
    gemini = FakeGemini(
        [
            call_response("email_send", {"to": "a@example.com"}, "e1"),
            text_response("I could not send that."),
        ]
    )
    result = await run_agent(
        session=session,
        agent=agent_with("get_current_datetime"),
        settings=settings,
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="Send the mail",
        task=None,
        context=None,
        trigger="chat",
    )
    assert called["email"] is False
    assert result.pending_approvals == []
    assert "not allowed" in result.steps[0].result


@pytest.mark.asyncio
async def test_runner_stops_at_max_steps(session):
    settings = make_settings()
    registry = registry_with_clock()
    gemini = FakeGemini([call_response("get_current_datetime", {}, f"c{i}") for i in range(4)])
    result = await run_agent(
        session=session,
        agent=agent_with("get_current_datetime", max_steps=2),
        settings=settings,
        registry=registry,
        gemini=gemini,
        agents={},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="Keep going",
        task=None,
        context=None,
        trigger="chat",
    )
    assert result.status == "with_human"
    assert result.handled_by == "human"
    assert result.reply == "I've passed this to our team. Someone will reply here shortly."
    assert len(gemini.calls) == 2


@pytest.mark.asyncio
async def test_side_effect_tool_waits_for_approval(session):
    from app.core.approvals import execute_approval, reject_approval
    from app.core.registry import ToolSpec
    from app.db.models import Approval

    settings = make_settings()
    registry = Registry()
    called = {"n": 0}

    async def send(ctx, to: str, subject: str, body: str):
        called["n"] += 1
        return {"status": "sent", "to": to}

    registry.register(
        ToolSpec(
            name="email_send",
            description="send",
            parameters={
                "type": "object",
                "properties": {
                    "to": {"type": "string"},
                    "subject": {"type": "string"},
                    "body": {"type": "string"},
                },
                "required": ["to", "subject", "body"],
            },
            implementation=send,
            side_effect=True,
        )
    )
    agent = agent_with("email_send")
    gemini = FakeGemini(
        [
            call_response("email_send", {"to": "buyer@example.com", "subject": "Invoice", "body": "Please pay."}, "s1"),
            text_response("Waiting for approval."),
        ]
    )
    result = await run_agent(
        session=session,
        agent=agent,
        settings=settings,
        registry=registry,
        gemini=gemini,
        agents={"office-assistant": agent},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="Email the buyer",
        task=None,
        context={"page": "invoice"},
        trigger="chat",
    )
    assert called["n"] == 0
    assert len(result.pending_approvals) == 1
    approval = await session.get(Approval, result.pending_approvals[0])
    assert approval.status == "pending"
    approved = await execute_approval(
        session,
        approval,
        decided_by="dana",
        registry=registry,
        settings=settings,
        gemini=gemini,
        agents={"office-assistant": agent},
    )
    assert approved.status == "executed"
    assert called["n"] == 1

    gemini.responses.append(call_response("email_send", {"to": "a@example.com", "subject": "No", "body": "No"}, "s2"))
    gemini.responses.append(text_response("I will not send it."))
    second = await run_agent(
        session=session,
        agent=agent,
        settings=settings,
        registry=registry,
        gemini=gemini,
        agents={"office-assistant": agent},
        conversation_id=None,
        customer_id="plant",
        user_id="staff-1",
        message="Email again",
        task=None,
        context=None,
        trigger="chat",
    )
    rejected = await session.get(Approval, second.pending_approvals[0])
    rejected = await reject_approval(session, rejected, decided_by="dana", reason="Not now")
    assert rejected.status == "rejected"
    assert called["n"] == 1
