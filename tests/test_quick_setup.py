"""Quick setup creates a company, a website-assistant widget and an embed snippet. Platform admins only."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db.models import Customer, CustomerAgent, CustomerSource, User, Widget
from app.companies import save_company_config
from app.db.repositories import save_customer, sync_agents
from app.staff.sessions import SESSION_COOKIE, open_staff_session

BODY = {
    "business_name": "Acme Valves",
    "website_url": "https://www.acme-valves.example/about",
    "lead_email": "sales@acme-valves.example",
    "description": "Industrial valves.",
}


async def _sign_in(application, client, *, platform: bool) -> dict:
    async with application.state.session_factory() as session:
        user = User(
            id="boss" if platform else "plain",
            customer_id=None if platform else "acme_test",
            name="Boss",
            role="platform_admin" if platform else "admin",
            email="boss@example.com",
            active=True,
            allowed_agents=[],
        )
        session.add(user)
        await session.commit()
        raw = await open_staff_session(
            session, user_id=user.id, customer_id=user.customer_id, platform_admin=platform
        )
    client.cookies.set(SESSION_COOKIE, raw)
    client.cookies.set("staff_csrf", "token")
    return {"X-CSRF-Token": "token"}


@pytest.mark.asyncio
async def test_quick_setup_for_platform_admins_only(api):
    client, application = api
    async with application.state.session_factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=["office-assistant"], sources=[])
    headers = await _sign_in(application, client, platform=False)
    refused = await client.post("/staff/companies/quick-setup", headers=headers, json=BODY)
    assert refused.status_code == 403

    headers = await _sign_in(application, client, platform=True)
    response = await client.post("/staff/companies/quick-setup", headers=headers, json=BODY)
    assert response.status_code == 200
    body = response.json()
    assert body["company_id"] == "acme-valves"
    assert f'data-key="{body["public_key"]}"' in body["snippet"]
    assert body["snippet"].startswith("<script src=")
    assert "/widget.js" in body["snippet"]
    async with application.state.session_factory() as session:
        assert await session.get(Customer, "acme-valves") is not None
        agents = list((await session.execute(select(CustomerAgent.agent_name).where(CustomerAgent.customer_id == "acme-valves"))).scalars())
        sources = list((await session.execute(select(CustomerSource.source).where(CustomerSource.customer_id == "acme-valves"))).scalars())
        assert agents == ["website-assistant"]
        assert sources == ["website"]
        widget = (await session.execute(select(Widget).where(Widget.company_id == "acme-valves"))).scalars().one()
        assert widget.agent_name == "website-assistant"
        assert widget.allowed_origins == ["https://www.acme-valves.example"]
        assert widget.handoff_mode == "notify"
        assert widget.handoff_email == "sales@acme-valves.example"


@pytest.mark.asyncio
async def test_embed_session_cannot_use_another_agent(api):
    client, application = api
    async with application.state.session_factory() as session:
        await sync_agents(session)
        await save_customer(
            session, customer_id="acme_test", name="Acme", agents=["office-assistant", "orchestrator"], sources=[]
        )
        user = User(
            id="embed-user", customer_id="acme_test", name="Eve", role="admin",
            email="eve@example.com", active=True, allowed_agents=[],
        )
        session.add(user)
        await session.commit()
        raw = await open_staff_session(
            session, user_id=user.id, customer_id="acme_test", platform_admin=False, embedded=True
        )
        await save_company_config(session, application.state.settings, "acme_test", {"embed_agent": "office-assistant"}, {})
    client.cookies.set(SESSION_COOKIE, raw)
    client.cookies.set("staff_csrf", "token")
    headers = {"X-CSRF-Token": "token"}
    other = await client.post("/staff/conversations", headers=headers, json={"agent_name": "orchestrator"})
    assert other.status_code == 403
    listed = await client.get("/staff/agents")
    assert [item["name"] for item in listed.json()] == ["office-assistant"]
    fixed = await client.post("/staff/conversations", headers=headers, json={"agent_name": "office-assistant"})
    assert fixed.status_code == 200
