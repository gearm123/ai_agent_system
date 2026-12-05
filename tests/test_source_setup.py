"""Pending handoffs in monitoring, and nightly syncs of sources that are not set up."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import delete, select

from app.core.monitoring import company_monitoring
from app.db.models import Conversation, Job, Schedule, SourceSync, utcnow
from app.db.repositories import save_customer, sync_agents
from app.queue.jobs import SYNC_KNOWLEDGE
from app.queue.schedules import enqueue_due_schedules
from tests.conftest import make_settings


@pytest.mark.asyncio
async def test_pending_handoffs_include_open_notify_requests(session):
    await sync_agents(session)
    for company in ("one", "two"):
        await save_customer(session, customer_id=company, name=company, agents=["office-assistant"])
    rows = [
        ("one", "human", None),
        ("one", "agent", {"follow_up": True}),
        ("one", "agent", {"follow_up": False}),
        ("one", "agent", None),
        ("two", "agent", {"follow_up": True}),
    ]
    for company, handled_by, contact in rows:
        session.add(
            Conversation(customer_id=company, agent_name="office-assistant", handled_by=handled_by, escalation_contact=contact)
        )
    await session.commit()
    numbers = await company_monitoring(session)
    assert numbers["one"]["handoffs"] == 2
    assert numbers["two"]["handoffs"] == 1


@pytest.mark.asyncio
async def test_nightly_sync_skips_sources_that_are_not_set_up(session):
    await sync_agents(session)
    await save_customer(
        session, customer_id="bare", name="Bare", agents=["office-assistant"], sources=["email", "outlook_mail", "website", "uploads"]
    )
    # Saving the company already queued a first sync; start from a night with an earlier failure.
    await session.execute(delete(Job))
    earlier = await session.get(SourceSync, ("bare", "email"))
    earlier.status = "failed"
    await session.execute(delete(SourceSync).where(SourceSync.source == "outlook_mail"))
    session.add(
        Schedule(customer_id="bare", job_kind=SYNC_KNOWLEDGE, cron="0 2 * * *", timezone="UTC", enabled=True, next_run_at=utcnow() - timedelta(minutes=1))
    )
    await session.commit()
    await enqueue_due_schedules(session, make_settings())
    jobs = (await session.execute(select(Job).where(Job.kind == SYNC_KNOWLEDGE))).scalars().all()
    assert [job.payload["source"] for job in jobs] == ["uploads"]
    row = await session.get(SourceSync, ("bare", "email"))
    assert row.status == "not_set_up"
    assert await session.get(SourceSync, ("bare", "outlook_mail")) is None
