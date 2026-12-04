"""The change history page's endpoint, for managers and admins."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.db.models import ChangeRecord, User
from app.staff.sessions import open_staff_session
from tests.test_change_decisions import _run, _staff
from tests.test_write_policy import UPDATE, backend  # noqa: F401


async def _person(application, user_id: str, role: str) -> dict:
    async with application.state.session_factory() as session:
        session.add(User(id=user_id, customer_id="acme_test", name=user_id, role=role, allowed_agents=[]))
        await session.commit()
        token = await open_staff_session(session, user_id=user_id, customer_id="acme_test", platform_admin=False)
    return {"X-Staff-Session": token}


@pytest.mark.asyncio
async def test_history_is_for_managers_and_admins_of_the_company(api, backend):
    client, application = api
    admin = await _staff(application)
    await _run(client, application, admin, UPDATE)
    found = (await client.get("/staff/changes", headers=admin)).json()
    [item] = found["items"]
    assert found["total"] == 1
    assert (item["user"], item["agent"], item["tool"], item["target"]) == ("dana", "office-assistant", "company_api_request", "/leads/212")
    assert item["summary"] == "lead 212: status new → contacted" and item["status"] == "applied"
    assert item["reversible"] and item["message_id"] and item["link"].startswith("/chat?conversation=")
    for role in ("staff", "support"):
        assert (await client.get("/staff/changes", headers=await _person(application, role, role))).status_code == 403
    other = await _staff(application, "omar", "beta_test")
    assert (await client.get("/staff/changes", headers=other)).json()["items"] == []
    assert (await client.post(f"/staff/changes/{item['message_id']}/reject", headers=other)).status_code == 404
    support = {"X-Staff-Session": (await _person(application, "sue", "support"))["X-Staff-Session"]}
    assert (await client.post(f"/staff/changes/{item['message_id']}/reject", headers=support)).status_code == 404

    manager = await _person(application, "mia", "manager")
    [seen] = (await client.get("/staff/changes", headers=manager)).json()["items"]
    assert seen["link"] == ""  # another person's private chat is not opened to them
    assert (await client.post(f"/staff/changes/{seen['message_id']}/reject", headers=manager)).status_code == 200
    assert backend.lead["status"] == "new"
    [after] = (await client.get("/staff/changes", headers=manager)).json()["items"]
    assert after["status"] == "reverted" and after["message_id"] is None


@pytest.mark.asyncio
async def test_filters_and_pages(api, backend):
    client, application = api
    admin = await _staff(application)
    await _run(client, application, admin, UPDATE)
    await _run(client, application, admin, {**UPDATE, "body": {"status": "won"}})
    async with application.state.session_factory() as session:
        first = (await session.execute(select(ChangeRecord).order_by(ChangeRecord.created_at))).scalars().first()
        first.created_at = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
        first.status = "accepted"
        await session.commit()

    async def targets(query: str) -> list[str]:
        return [item["status"] for item in (await client.get(f"/staff/changes?{query}", headers=admin)).json()["items"]]

    assert await targets("") == ["applied", "accepted"]  # newest first
    assert await targets("status=accepted") == ["accepted"]
    assert await targets("date_from=2026-01-15&date_to=2026-01-15") == ["accepted"]
    assert await targets("date_from=2026-02-01") == ["applied"]
    assert await targets("page=2") == []
    assert (await client.get("/staff/changes?status=nonsense", headers=admin)).status_code == 422
