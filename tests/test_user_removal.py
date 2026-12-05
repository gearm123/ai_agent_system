"""Removing a person from a company."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.companies.keys import issue_key
from app.db.models import CompanyKey, Message, StaffLoginToken, StaffSession, User
from app.db.repositories import add_message, create_conversation, save_customer, sync_agents
from app.staff.login import issue_token
from app.staff.sessions import open_staff_session

AGENT = "office-assistant"


async def _company(api):
    client, application = api
    factory = application.state.session_factory
    async with factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=[AGENT], sources=[])
        session.add_all([
            User(id="dana", customer_id="acme_test", name="Dana", email="dana@acme.example", role="admin", allowed_agents=[]),
            User(id="noa", customer_id="acme_test", name="Noa Levi", email="noa@acme.example", phone="+1-555", role="staff", allowed_agents=[]),
            User(id="root", customer_id=None, name="Root", email="root@x.example", role="platform_admin", allowed_agents=[]),
        ])
        await session.commit()
        heads = {
            who: {"X-Staff-Session": await open_staff_session(session, user_id=who, customer_id="acme_test", platform_admin=who == "root")}
            for who in ("dana", "noa", "root")
        }
    return client, application, factory, heads


async def test_removal_anonymises_and_revokes_but_keeps_history(api):
    client, application, factory, heads = await _company(api)
    async with factory() as session:
        await issue_key(session, "acme_test", "noa", personal=True)
        await issue_token(
            session, purpose="invite", email="noa@acme.example", minutes=60, customer_id="acme_test", user_id="noa",
            role="staff", name="Noa Levi", secret=application.state.settings.api_key,
        )
        await issue_token(session, purpose="magic", email="noa@acme.example", minutes=15)
        chat = await create_conversation(session, customer_id="acme_test", agent_name=AGENT, user_id="noa", trigger="chat")
        await add_message(session, conversation_id=chat.id, run_id=None, role="user", type="text", content={"text": "Hello"})
        await add_message(session, conversation_id=chat.id, run_id=None, role="model", type="text", content={"text": "Hi", "author_id": "noa", "author_name": "Noa Levi"})
        await add_message(session, conversation_id=chat.id, run_id=None, role="user", type="event", content={"text": "Claimed by Noa Levi."})
        await session.commit()

    assert (await client.delete("/staff/users/noa", headers=heads["dana"])).status_code == 200

    assert (await client.get("/me", headers=heads["noa"])).status_code == 401
    listed = (await client.get("/staff/users", headers=heads["dana"])).json()["users"]
    assert [row["id"] for row in listed] == ["dana"]
    assert (await client.patch("/staff/users/noa", json={"active": True}, headers=heads["dana"])).status_code == 404
    async with factory() as session:
        noa = await session.get(User, "noa")
        assert (noa.name, noa.phone, noa.active) == ("Removed user", None, False)
        assert noa.email.endswith("@removed.invalid")
        assert await session.scalar(select(func.count()).select_from(CompanyKey)) == 0
        assert await session.scalar(select(func.count()).select_from(StaffLoginToken)) == 0
        sessions = await session.scalars(select(StaffSession).where(StaffSession.user_id == "noa"))
        assert all(row.revoked_at for row in sessions)
        contents = [row.content for row in await session.scalars(select(Message).order_by(Message.seq))]
        assert [item["text"] for item in contents] == ["Hello", "Hi", "Claimed by Removed user."]
        assert "Noa" not in str(contents)
    again = await client.post("/staff/users/invite", json={"email": "noa@acme.example", "role": "staff"}, headers=heads["dana"])
    assert again.status_code == 200, again.text


async def test_not_yourself_not_the_last_admin_and_not_by_staff(api):
    client, _application, factory, heads = await _company(api)
    assert (await client.delete("/staff/users/dana", headers=heads["noa"])).status_code == 403
    assert (await client.delete("/staff/users/dana", headers=heads["dana"])).status_code == 400
    assert (await client.delete("/staff/users/root", headers=heads["dana"])).status_code == 404
    assert (await client.delete("/staff/users/noa", headers=heads["root"])).status_code == 200
    async with factory() as session:
        assert (await session.get(User, "dana")).name == "Dana"


async def test_a_company_admin_cannot_leave_the_company_without_an_admin(api):
    client, _application, _factory, heads = await _company(api)
    for change in ({"active": False}, {"role": "staff"}):
        refused = await client.patch("/staff/users/dana", json=change, headers=heads["dana"])
        assert refused.status_code == 400 and "last admin" in refused.json()["detail"]
    users = (await client.get("/staff/users", headers=heads["dana"])).json()["users"]
    assert not any(row["last_admin"] for row in users)


@pytest.mark.parametrize("change", [None, {"active": False}, {"role": "staff"}])
async def test_a_platform_admin_may_leave_the_company_without_an_admin(api, change):
    client, _application, _factory, heads = await _company(api)
    users = (await client.get("/staff/users", headers=heads["root"])).json()["users"]
    assert {row["id"] for row in users if row["last_admin"]} == {"dana"}
    if change is None:
        done = await client.delete("/staff/users/dana", headers=heads["root"])
    else:
        done = await client.patch("/staff/users/dana", json=change, headers=heads["root"])
    assert done.status_code == 200, done.text
