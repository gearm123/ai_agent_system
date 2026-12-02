"""A due reminder is a plain notice; the agent runs only for reminders created as tasks."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.types import AgentPermissions, ToolContext
from app.db.models import Conversation, Job, Message, Reminder, utcnow
from app.db.repositories import create_reminder
from app.tools.reminders import create_reminder_tool
from app.worker import process_available
from tests.fakes import FakeGemini, text_response
from tests.test_worker import _ctx


async def _fire(api, run_task: bool):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await client.put("/customers/plant", headers=admin, json={"name": "Plant", "agents": ["office-assistant"]})
    application.state.gemini = FakeGemini([text_response("Done.")])
    async with application.state.session_factory() as session:
        conversation = Conversation(customer_id="plant", agent_name="office-assistant", user_id="dana")
        session.add(conversation)
        await session.commit()
        await create_reminder(
            session,
            customer_id="plant",
            agent_name="office-assistant",
            user_id="dana",
            text="check the drone site",
            due_at=utcnow() - timedelta(minutes=5),
            run_task=run_task,
        )
    await process_available(application.state.session_factory, _ctx(application, application.state.gemini))
    async with application.state.session_factory() as session:
        jobs = [row.kind for row in (await session.execute(select(Job))).scalars()]
        texts = [row.content.get("text") for row in (await session.execute(select(Message))).scalars()]
        reminder = (await session.execute(select(Reminder))).scalar_one()
    assert reminder.status == "sent"
    return application.state.gemini.calls, jobs, texts


@pytest.mark.asyncio
async def test_plain_reminder_posts_a_notice_without_running_the_agent(api):
    calls, jobs, texts = await _fire(api, run_task=False)
    assert calls == []
    assert "resume_run" not in jobs
    assert texts == ["⏰ Reminder: check the drone site"]


@pytest.mark.asyncio
async def test_task_reminder_runs_the_agent(api):
    calls, jobs, texts = await _fire(api, run_task=True)
    assert calls
    assert "resume_run" in jobs
    assert "⏰ Reminder: check the drone site" not in texts


@pytest.mark.asyncio
@pytest.mark.parametrize("deleted", [False, True])
async def test_reminder_posts_in_the_chat_it_was_created_in(api, deleted):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await client.put("/customers/plant", headers=admin, json={"name": "Plant", "agents": ["office-assistant"]})
    application.state.gemini = FakeGemini([])
    async with application.state.session_factory() as session:
        own = Conversation(customer_id="plant", agent_name="office-assistant", user_id="dana")
        newer = Conversation(customer_id="plant", agent_name="office-assistant", user_id="dana")
        session.add(own)
        await session.commit()
        session.add(newer)
        await session.commit()
        ctx = ToolContext(
            agent_name="office-assistant",
            customer_id="plant",
            user_id="dana",
            conversation_id=own.id,
            run_id="r",
            settings=application.state.settings,
            session=session,
            permissions=AgentPermissions(),
            context={},
            delegation_depth=0,
            gemini=None,
            registry=None,
            agents={},
        )
        await create_reminder_tool(ctx, "check the drone site", "2020-01-01T09:00:00")
        if deleted:
            await session.delete(own)
            await session.commit()
        expected = newer.id if deleted else own.id
    await process_available(application.state.session_factory, _ctx(application, application.state.gemini))
    async with application.state.session_factory() as session:
        message = (await session.execute(select(Message))).scalar_one()
    assert message.conversation_id == expected
