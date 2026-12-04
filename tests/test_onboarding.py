"""The onboarding wizard's endpoints."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db.models import CustomerConfig, Job, User
from app.db.repositories import customer_agent_names, customer_source_names, sync_agents
from app.staff.sessions import open_staff_session

NEW = {"name": "Noa Bakery", "description": "Bread.", "languages": ["he", "en"]}


async def _session(application, user_id: str, role: str, company: str | None) -> dict:
    async with application.state.session_factory() as session:
        await sync_agents(session)
        session.add(User(id=user_id, customer_id=company, name=user_id, role=role, allowed_agents=[]))
        await session.commit()
        token = await open_staff_session(session, user_id=user_id, customer_id=company, platform_admin=role == "platform_admin")
    return {"X-Staff-Session": token}


@pytest.mark.asyncio
async def test_a_company_is_onboarded_and_can_be_resumed(api):
    client, application = api
    root = await _session(application, "root", "platform_admin", None)
    first = (await client.post("/staff/onboarding", headers=root, json=NEW)).json()
    second = (await client.post("/staff/onboarding", headers=root, json=NEW)).json()
    assert (first["company_id"], second["company_id"]) == ("noa-bakery", "noa-bakery-2")  # never overwritten
    assert first["step"] == "website" and first["languages"] == ["he", "en"]
    url = "/staff/onboarding/noa-bakery"
    assert (await client.post(f"{url}/website", headers=root, json={"url": "not a site"})).status_code == 400
    added = await client.post(f"{url}/website", headers=root, json={"url": "bakery.example"})
    assert added.status_code == 200 and added.json()["website_url"] == "https://bakery.example"
    saved = await client.patch(url, headers=root, json={"step": "widget", "name": "Noa's"})
    assert saved.status_code == 200
    listed = {row["company_id"]: row for row in (await client.get("/staff/onboarding", headers=root)).json()}
    assert (listed["noa-bakery"]["step"], listed["noa-bakery"]["name"], listed["noa-bakery"]["description"]) == ("widget", "Noa's", "Bread.")
    async with application.state.session_factory() as session:
        assert await customer_agent_names(session, "noa-bakery") == ["website-assistant"]
        assert await customer_source_names(session, "noa-bakery") == ["website"]
        jobs = (await session.execute(select(Job).where(Job.customer_id == "noa-bakery"))).scalars().all()
        assert [job.payload["source"] for job in jobs] == ["website"]
        assert (await session.get(CustomerConfig, "noa-bakery")).onboarding["step"] == "widget"
    # The rest of the wizard uses the ordinary endpoints, on the selected company.
    assert (await client.post("/auth/switch", headers=root, json={"company_id": "noa-bakery"})).status_code == 200
    status = (await client.get("/staff/sources", headers=root)).json()
    assert next(row for row in status["sources"] if row["source"] == "website")["status"] == "pending"
    widget = await client.post("/staff/widgets", headers=root, json={"agent_name": "website-assistant", "allowed_origins": ["https://bakery.example"]})
    assert widget.status_code == 200 and widget.json()["snippets"]["bubble"]


@pytest.mark.asyncio
async def test_only_platform_admins_and_valid_steps(api):
    client, application = api
    root = await _session(application, "root", "platform_admin", None)
    await client.post("/staff/onboarding", headers=root, json=NEW)
    admin = await _session(application, "dana", "admin", "noa-bakery")
    for method, path, body in (
        ("GET", "/staff/onboarding", None), ("POST", "/staff/onboarding", NEW),
        ("PATCH", "/staff/onboarding/noa-bakery", {"step": "done"}),
        ("POST", "/staff/onboarding/noa-bakery/website", {"url": "https://x.example"}),
    ):
        assert (await client.request(method, path, headers=admin, json=body)).status_code == 403, path
    assert (await client.post("/staff/onboarding", headers=root, json={**NEW, "languages": []})).status_code == 422
    assert (await client.post("/staff/onboarding", headers=root, json={**NEW, "name": "  "})).status_code == 400
    assert (await client.patch("/staff/onboarding/noa-bakery", headers=root, json={"step": "nonsense"})).status_code == 422
    assert (await client.patch("/staff/onboarding/unknown", headers=root, json={"step": "done"})).status_code == 404
