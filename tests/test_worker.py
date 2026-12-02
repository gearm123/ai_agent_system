"""The worker claims jobs, sends notifications, and delivers into a conversation."""

from __future__ import annotations

from datetime import timedelta, timezone

import pytest
from sqlalchemy import select

from app.channels.deliver import send_to_conversation
from app.db.models import Conversation, Job, Message, Notification, Reminder, Schedule, utcnow
from app.notifications import notify
from app.queue.handlers import WorkerContext
from app.queue.jobs import claim_job, claim_sql, enqueue, release_stale
from app.worker import process_available
from tests.fakes import FakeGemini, text_response


def _ctx(application, gemini=None) -> WorkerContext:
    return WorkerContext(
        settings=application.state.settings,
        registry=application.state.registry,
        gemini=gemini or application.state.gemini,
        agents=application.state.agents,
        worker_id="test",
    )


@pytest.mark.asyncio
async def test_claim_takes_each_job_once(api):
    _client, application = api
    factory = application.state.session_factory
    async with factory() as session:
        await enqueue(session, "notify", {"notification_ids": []})
        await enqueue(session, "notify", {"notification_ids": []})
    async with factory() as session:
        first = await claim_job(session, "a")
    async with factory() as session:
        second = await claim_job(session, "b")
    async with factory() as session:
        third = await claim_job(session, "c")
    assert first is not None and second is not None
    assert first.id != second.id
    assert third is None
    assert "FOR UPDATE SKIP LOCKED" in claim_sql("postgresql")
    assert "SKIP LOCKED" not in claim_sql("sqlite")


@pytest.mark.asyncio
async def test_stale_running_job_can_be_claimed_again(api):
    _client, application = api
    factory = application.state.session_factory
    async with factory() as session:
        job = await enqueue(session, "notify", {"notification_ids": []}, max_attempts=3)
        job.status = "running"
        job.attempts = 1
        job.locked_at = utcnow() - timedelta(hours=1)
        job.locked_by = "dead"
        await session.commit()
        await release_stale(session, 60)
    async with factory() as session:
        claimed = await claim_job(session, "fresh")
    assert claimed is not None
    assert claimed.id == job.id
    assert claimed.status == "running"
    assert claimed.locked_by == "fresh"


@pytest.mark.asyncio
async def test_notify_records_each_channel(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await client.put("/customers/plant", headers=admin, json={"name": "Plant", "agents": ["office-assistant"]})
    dana = await client.post("/customers/plant/keys", headers=admin, json={"user_id": "dana"})
    key = {"X-API-Key": dana.json()["key"]}
    async with application.state.session_factory() as session:
        await notify(
            session,
            "dana",
            "plain",
            {"text": "Hello", "phone": "15550001111"},
            ["in_app", "whatsapp"],
            customer_id="plant",
        )
    await process_available(application.state.session_factory, _ctx(application))
    listed = await client.get("/notifications", headers=key)
    assert listed.status_code == 200
    body = listed.json()
    assert body[0]["body"] == "Hello"
    assert body[0]["status"] == "sent"
    async with application.state.session_factory() as session:
        rows = list((await session.execute(select(Notification).where(Notification.customer_id == "plant"))).scalars())
    by_channel = {row.channel: row for row in rows}
    assert by_channel["in_app"].status == "sent"
    assert by_channel["in_app"].attempts == 1
    assert by_channel["whatsapp"].status == "failed"
    assert "not configured" in (by_channel["whatsapp"].error or "")


@pytest.mark.asyncio
async def test_send_to_conversation_writes_the_web_thread(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await client.put("/customers/plant", headers=admin, json={"name": "Plant", "agents": ["office-assistant"]})
    created = await client.post("/customers/plant/keys", headers=admin, json={"user_id": "dana"})
    key = {"X-API-Key": created.json()["key"]}
    async with application.state.session_factory() as session:
        conversation = Conversation(
            customer_id="plant",
            agent_name="office-assistant",
            user_id="dana",
            channel="web",
            status="open",
            trigger="chat",
        )
        session.add(conversation)
        await session.commit()
        await session.refresh(conversation)
        result = await send_to_conversation(conversation, "A person approved the email.", session=session, settings=application.state.settings)
        conversation_id = conversation.id
    assert result["status"] == "sent"
    messages = await client.get(f"/conversations/{conversation_id}/messages", headers=key)
    assert messages.status_code == 200
    assert messages.json()[-1]["content"]["text"] == "A person approved the email."


@pytest.mark.asyncio
async def test_due_reminder_notifies_and_resumes_on_the_worker(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await client.put("/customers/plant", headers=admin, json={"name": "Plant", "agents": ["office-assistant"]})
    application.state.gemini = FakeGemini([text_response("I will follow up on the invoice.")])
    async with application.state.session_factory() as session:
        session.add(Conversation(customer_id="plant", agent_name="office-assistant", user_id="dana"))
        session.add(
            Reminder(
                customer_id="plant",
                agent_name="office-assistant",
                user_id="dana",
                text="Check the drone site.",
                due_at=utcnow() - timedelta(minutes=5),
                status="pending",
            )
        )
        await session.commit()
    await process_available(application.state.session_factory, _ctx(application, application.state.gemini))
    async with application.state.session_factory() as session:
        texts = [row.content.get("text") for row in (await session.execute(select(Message))).scalars()]
        jobs = list((await session.execute(select(Job))).scalars())
    assert "⏰ Reminder: Check the drone site." in texts
    assert not any(row.kind == "resume_run" for row in jobs)
    assert application.state.gemini.calls == []
    async with application.state.session_factory() as session:
        session.add(
            Reminder(
                customer_id="plant",
                agent_name="office-assistant",
                user_id="dana",
                text="Check invoice INV-7001.",
                due_at=utcnow() - timedelta(minutes=5),
                status="pending",
                run_task=True,
            )
        )
        await session.commit()
    await process_available(application.state.session_factory, _ctx(application, application.state.gemini))
    async with application.state.session_factory() as session:
        reminder = (await session.execute(select(Reminder).where(Reminder.run_task))).scalar_one()
        jobs = list((await session.execute(select(Job))).scalars())
        notes = list((await session.execute(select(Notification))).scalars())
    assert reminder.status == "sent"
    assert any(row.kind == "resume_run" and row.status == "done" for row in jobs)
    assert any(row.channel == "in_app" and row.status == "sent" and "INV-7001" in row.body for row in notes)
    event = application.state.gemini.calls[0]["contents"][0].parts[0].text
    assert event.startswith("[System event] Reminder is due:")
    assert "Current date and time:" in application.state.gemini.calls[0]["system_instruction"]


@pytest.mark.asyncio
async def test_due_schedule_runs_the_agent_as_an_event(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await client.put("/customers/plant", headers=admin, json={"name": "Plant", "agents": ["office-assistant"]})
    saved = await client.put(
        "/customers/plant/schedules",
        headers=admin,
        json={
            "agent_name": "office-assistant",
            "cron": "0 4 * * 1-5",
            "timezone": "Asia/Jerusalem",
            "task": "Prepare the weekday morning executive briefing.",
        },
    )
    assert saved.status_code == 200
    assert saved.json()["next_run_at"]
    application.state.gemini = FakeGemini([text_response("Here is the briefing.")])
    async with application.state.session_factory() as session:
        row = await session.get(Schedule, saved.json()["id"])
        row.next_run_at = utcnow() - timedelta(minutes=1)
        await session.commit()
        original_next = row.next_run_at
    await process_available(application.state.session_factory, _ctx(application, application.state.gemini))
    async with application.state.session_factory() as session:
        row = await session.get(Schedule, saved.json()["id"])
        jobs = list((await session.execute(select(Job).where(Job.kind == "resume_run"))).scalars())
    assert row.last_run_at is not None
    following = row.next_run_at if row.next_run_at.tzinfo else row.next_run_at.replace(tzinfo=timezone.utc)
    previous = original_next if original_next.tzinfo else original_next.replace(tzinfo=timezone.utc)
    assert following > previous
    assert jobs and jobs[0].status == "done"
    assert application.state.gemini.calls[0]["contents"][0].parts[0].text.startswith("[System event] Prepare the weekday")
