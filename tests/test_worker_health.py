"""The worker's heartbeat endpoint, and the staff app's Hebrew error messages."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Job, utcnow
from app.staff.hebrew import translate
from app.worker import WORKER_HEARTBEAT, _touch_worker


async def test_worker_health_is_200_when_fresh_and_503_when_stale(api):
    client, application = api
    never = await client.get("/health/worker")
    assert (never.status_code, never.json()["seconds_ago"]) == (503, None)
    async with application.state.session_factory() as session:
        await _touch_worker(session, "test")
    fresh = await client.get("/health/worker")
    assert (fresh.status_code, fresh.json()["status"]) == (200, "ok")
    async with application.state.session_factory() as session:
        row = await session.get(Job, WORKER_HEARTBEAT)
        row.finished_at = utcnow() - timedelta(minutes=10)
        await session.commit()
    stale = await client.get("/health/worker")
    assert stale.status_code == 503 and 590 <= stale.json()["seconds_ago"] <= 700
    assert (await client.get("/health")).json() == {"status": "ok"}


async def test_worker_health_is_503_when_the_database_is_unreachable(api, monkeypatch):
    client, _application = api

    async def down(*_args, **_kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(AsyncSession, "get", down)
    gone = await client.get("/health/worker")
    assert (gone.status_code, gone.json()) == (503, {"status": "database unavailable"})
    assert (await client.head("/health/worker")).status_code == 503


async def test_errors_are_hebrew_only_when_the_staff_app_asks(api):
    client, _application = api
    headers = {"X-API-Key": "test-key"}
    english = await client.get("/telegram/missing", headers={**headers, "Accept-Language": "he"})
    assert english.json() == {"configured": False}
    gone = await client.delete("/telegram/missing", headers=headers)
    assert gone.json()["detail"] == "This company has no Telegram bot."
    hebrew = {**headers, "X-Staff-Lang": "he"}
    assert (await client.delete("/telegram/missing", headers=hebrew)).json()["detail"] == "לחברה הזו אין בוט טלגרם."
    invalid = await client.put("/telegram/missing", json={}, headers=hebrew)
    assert invalid.status_code == 422 and invalid.json()["detail"][0]["msg"] == "שדה חובה"
    assert translate("Sync stopped: Drive is not configured") == "הסנכרון נעצר: Drive לא מוגדר"
    assert translate("something new") == "something new"
