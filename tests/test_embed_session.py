"""The embedded chat signs requests with a header, since third-party iframes get no cookies."""

from __future__ import annotations

import pytest

from app.db.models import User
from app.db.repositories import save_customer, sync_agents
from app.staff.sessions import open_staff_session


async def _embed_session(application) -> str:
    async with application.state.session_factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=["office-assistant"], sources=[])
        user = User(
            id="embed-user", customer_id="acme_test", name="Eve", role="admin",
            email="eve@example.com", active=True, allowed_agents=[],
        )
        session.add(user)
        await session.commit()
        return await open_staff_session(
            session, user_id=user.id, customer_id="acme_test", platform_admin=False, embedded=True
        )


@pytest.mark.asyncio
async def test_session_header_works_without_cookies(api):
    client, application = api
    headers = {"X-Staff-Session": await _embed_session(application)}
    assert (await client.get("/staff/agents", headers=headers)).status_code == 200
    created = await client.post("/staff/conversations", headers=headers, json={"agent_name": "office-assistant"})
    assert created.status_code == 200


@pytest.mark.asyncio
async def test_invalid_session_header_is_rejected(api):
    client, application = api
    await _embed_session(application)
    response = await client.get("/staff/agents", headers={"X-Staff-Session": "ss_wrong"})
    assert response.status_code == 401
