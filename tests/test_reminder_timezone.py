"""Reminder times are read in the company timezone, stored as UTC, and shown back locally."""

from datetime import datetime, timezone

import pytest

from app.core.types import AgentPermissions, ToolContext
from app.db.models import Reminder
from app.tools.reminders import advance_due, company_zone, create_reminder_tool, list_reminders_tool


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("day", "utc_hour", "offset"),
    [("2027-01-15", 16, "+02:00"), ("2027-07-15", 15, "+03:00")],
)
async def test_1800_in_israel_is_stored_as_utc_and_shown_locally(api, day, utc_hour, offset):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await client.put(
        "/customers/plant", headers=admin, json={"name": "Plant", "agents": ["office-assistant"]}
    )
    saved = await client.put("/customers/plant/config", headers=admin, json={"timezone": "Asia/Jerusalem"})
    assert saved.status_code == 200
    async with application.state.session_factory() as session:
        ctx = ToolContext(
            agent_name="office-assistant",
            customer_id="plant",
            user_id="dana",
            conversation_id="c",
            run_id="r",
            settings=application.state.settings.model_copy(update={"timezone": "UTC"}),
            session=session,
            permissions=AgentPermissions(),
            context={},
            delegation_depth=0,
            gemini=None,
            registry=None,
            agents={},
        )
        created = await create_reminder_tool(ctx, "Call the supplier.", f"{day}T18:00:00")
        await session.commit()
    async with application.state.session_factory() as session:
        stored = await session.get(Reminder, created["id"])
        ctx.session = session
        listed = await list_reminders_tool(ctx)
    assert stored.due_at.replace(tzinfo=timezone.utc) == datetime.fromisoformat(f"{day}T{utc_hour}:00:00+00:00")
    assert created["due_at"] == f"{day}T18:00:00{offset}"
    assert listed["reminders"][0]["due_at"] == f"{day}T18:00:00{offset}"


@pytest.mark.asyncio
async def test_daily_recurrence_keeps_the_local_hour_across_dst(api):
    _, application = api
    async with application.state.session_factory() as session:
        settings = application.state.settings.model_copy(update={"timezone": "Asia/Jerusalem"})
        zone = await company_zone(session, settings, "no-config")
    due = datetime(2027, 3, 25, 16, 0, tzinfo=timezone.utc)  # 18:00 local, the day before clocks move
    assert advance_due(due, "daily", due, zone) == datetime(2027, 3, 26, 15, 0, tzinfo=timezone.utc)
