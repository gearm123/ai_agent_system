"""A repeating reminder is delivered once and then scheduled for the next time."""

from datetime import timedelta, timezone

import pytest
from sqlalchemy import select

from app.db.models import Notification, Reminder, utcnow
from app.worker import process_available
from tests.fakes import FakeGemini, text_response
from tests.test_worker import _ctx


@pytest.mark.asyncio
async def test_daily_reminder_moves_to_the_next_due_time(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await client.put("/customers/plant", headers=admin, json={"name": "Plant", "agents": ["office-assistant"]})
    application.state.gemini = FakeGemini([text_response("I noted the reminder.")])
    due = utcnow() - timedelta(minutes=5)
    async with application.state.session_factory() as session:
        session.add(
            Reminder(
                customer_id="plant",
                agent_name="office-assistant",
                user_id="dana",
                text="Check the Alumco invoice.",
                due_at=due,
                recurrence="daily",
                status="pending",
            )
        )
        await session.commit()
    await process_available(application.state.session_factory, _ctx(application, application.state.gemini))
    async with application.state.session_factory() as session:
        reminder = (await session.execute(select(Reminder))).scalar_one()
        notes = list((await session.execute(select(Notification))).scalars())
    next_due = reminder.due_at
    if next_due.tzinfo is None:
        next_due = next_due.replace(tzinfo=timezone.utc)
    assert reminder.status == "pending"
    assert next_due > utcnow()
    assert next_due - due >= timedelta(hours=23)
    assert any("Alumco" in row.body for row in notes)
