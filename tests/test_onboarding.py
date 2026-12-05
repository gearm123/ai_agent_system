"""The platform admin's customer setup page."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db.models import CustomerConfig, Job, User
from app.db.repositories import customer_agent_names, customer_source_names, sync_agents
from app.staff.sessions import open_staff_session

NEW = {"name": "Noa Bakery", "description": "Bread.", "business_type": "other", "extra_instructions": "Be brief."}
URL = "/staff/onboarding/noa-bakery"


async def _session(application, user_id: str, role: str, company: str | None) -> dict:
    async with application.state.session_factory() as session:
        await sync_agents(session)
        session.add(User(id=user_id, customer_id=company, name=user_id, role=role, allowed_agents=[]))
        await session.commit()
        token = await open_staff_session(session, user_id=user_id, customer_id=company, platform_admin=role == "platform_admin")
    return {"X-Staff-Session": token}


async def _created(client, application) -> dict:
    root = await _session(application, "root", "platform_admin", None)
    assert (await client.post("/staff/onboarding", headers=root, json=NEW)).status_code == 200
    assert (await client.post("/auth/switch", headers=root, json={"company_id": "noa-bakery"})).status_code == 200
    return root


@pytest.mark.asyncio
async def test_a_company_is_created_edited_and_listed(api):
    client, application = api
    root = await _created(client, application)
    second = (await client.post("/staff/onboarding", headers=root, json=NEW)).json()
    assert (second["company_id"], second["purposes"]) == ("noa-bakery-2", [])  # never overwritten
    saved = await client.patch(URL, headers=root, json={**NEW, "name": "Noa's", "extra_instructions": "Hi."})
    assert saved.status_code == 200
    listed = {row["company_id"]: row for row in (await client.get("/staff/onboarding", headers=root)).json()}
    row = listed["noa-bakery"]
    assert (row["name"], row["description"], row["business_type"], row["extra_instructions"]) == ("Noa's", "Bread.", "other", "Hi.")
    assert (await client.patch(URL, headers=root, json={**NEW, "name": "  "})).status_code == 400
    assert (await client.post("/staff/onboarding", headers=root, json={**NEW, "extra_instructions": "x" * 4001})).status_code == 422
    assert (await client.get("/staff/onboarding/unknown", headers=root)).status_code == 404


@pytest.mark.asyncio
async def test_purposes_enable_their_agents_and_keep_settings(api):
    client, application = api
    root = await _created(client, application)

    async def choose(*purposes):
        answer = await client.put(f"{URL}/purposes", headers=root, json={"purposes": list(purposes)})
        assert answer.status_code == 200 and sorted(answer.json()["purposes"]) == sorted(purposes)
        async with application.state.session_factory() as session:
            config = await session.get(CustomerConfig, "noa-bakery")
            return await customer_agent_names(session, "noa-bakery"), config.embed_agent or ""

    assert await choose("website") == (["website-assistant"], "")
    assert (await client.post(f"{URL}/website", headers=root, json={"url": "not a site"})).status_code == 400
    assert (await client.post(f"{URL}/website", headers=root, json={"url": "bakery.example"})).status_code == 200
    widget = await client.post("/staff/widgets", headers=root, json={"agent_name": "website-assistant", "allowed_origins": ["https://bakery.example"]})
    assert widget.status_code == 200
    agents, embedded = await choose("website", "admin", "internal")
    assert (sorted(agents), embedded) == (["admin-assistant", "office-assistant", "website-assistant"], "admin-assistant")
    saved = await client.put("/staff/settings", headers=root, json={"company_api_base_url": "https://crm.example"})
    assert saved.status_code == 200
    assert await choose() == ([], "")
    row = (await client.get(URL, headers=root)).json()
    assert (row["website_url"], row["api"], row["widgets"]) == ("https://bakery.example", True, 1)
    async with application.state.session_factory() as session:
        assert await customer_source_names(session, "noa-bakery") == ["website"]
        jobs = (await session.execute(select(Job).where(Job.customer_id == "noa-bakery"))).scalars().all()
        assert [job.payload["source"] for job in jobs] == ["website"]
    assert await choose("admin") == (["admin-assistant"], "admin-assistant")
    sent = await client.post("/uploads", headers=root, files={"file": ("menu.txt", b"Bread", "text/plain")})
    assert sent.status_code == 200
    assert [item["name"] for item in (await client.get(f"{URL}/uploads", headers=root)).json()] == ["menu.txt"]


@pytest.mark.asyncio
async def test_the_connection_test_makes_one_get_on_an_allowed_path(api, monkeypatch):
    client, application = api
    root = await _created(client, application)
    saved = await client.put("/staff/settings", headers=root, json={
        "company_api_mode": "live", "company_api_base_url": "https://crm.example",
        "company_api_token": "TOP-SECRET", "company_api_paths": ["/leads"],
    })
    assert saved.status_code == 200
    assert "TOP-SECRET" not in (await client.get("/staff/settings", headers=root)).text
    calls = []
    answers = [{"items": []}, {"error": "401", "body": "private"}]

    class Fake:
        async def request(self, method, path, **kwargs):
            calls.append((method, path))
            return answers.pop(0)

    monkeypatch.setattr("app.api.staff_app.get_company_api", lambda settings: Fake())
    url = "/staff/company-api/test"
    worked = await client.post(url, headers=root, json={"path": "/leads"})
    assert worked.json() == {"ok": True, "mode": "live", "detail": ""}
    for path in ("/orders", "leads", "/leads/../orders", "https://evil.test/leads"):
        assert (await client.post(url, headers=root, json={"path": path})).status_code == 400, path
    failed = await client.post(url, headers=root, json={"path": "/leads"})
    assert failed.json()["ok"] is False and "private" not in failed.text
    assert calls == [("GET", "/leads"), ("GET", "/leads")]
    answers.extend([{"items": []}, {"error": "Company API returned 404", "body": '{"message": "Pet not found TOP-SECRET", "trace": "private"}'}])
    sent = []

    class Query:
        async def request(self, method, path, params=None):
            sent.append((path, params))
            return answers.pop(0)

    monkeypatch.setattr("app.api.staff_app.get_company_api", lambda settings: Query())
    assert (await client.post(url, headers=root, json={"path": "/leads/find?status=a%20b"})).json()["ok"]
    assert sent == [("/leads/find", {"status": "a b"})]
    missing = await client.post(url, headers=root, json={"path": "/leads/9"})
    assert missing.json()["detail"] == "404 — Pet not found ***" and "private" not in missing.text
    assert (await client.post(url, headers=root, json={"path": "/orders?x=/leads"})).status_code == 400
    staff = await _session(application, "sam", "staff", "noa-bakery")
    assert (await client.post(url, headers=staff, json={"path": "/leads"})).status_code == 403


@pytest.mark.asyncio
async def test_the_setup_endpoints_are_for_platform_admins(api):
    client, application = api
    await _created(client, application)
    admin = await _session(application, "dana", "admin", "noa-bakery")
    for method, path, body in (
        ("GET", "/staff/onboarding", None), ("POST", "/staff/onboarding", NEW),
        ("GET", URL, None), ("PATCH", URL, NEW), ("PUT", f"{URL}/purposes", {"purposes": []}),
        ("GET", f"{URL}/uploads", None), ("POST", f"{URL}/website", {"url": "https://x.example"}),
    ):
        assert (await client.request(method, path, headers=admin, json=body)).status_code == 403, path


@pytest.mark.asyncio
async def test_a_platform_admin_sees_every_company_and_can_return_to_the_platform_view(api):
    client, application = api
    root = await _created(client, application)
    assert (await client.post("/staff/onboarding", headers=root, json=NEW)).status_code == 200
    for wanted in ("noa-bakery", "", "noa-bakery-2", ""):
        assert (await client.post("/auth/switch", headers=root, json={"company_id": wanted})).status_code == 200
        me = (await client.get("/me", headers=root)).json()
        assert me["platform_admin"] and "admin" in me["sections"]
        assert (me["company"] or {}).get("id", "") == wanted
        assert {"noa-bakery", "noa-bakery-2"} <= {row["id"] for row in me["companies"]}
    assert (await client.post("/auth/switch", headers=root, json={"company_id": "nope"})).status_code == 404
    admin = await _session(application, "ada", "admin", "noa-bakery")
    assert (await client.get("/me", headers=admin)).json()["companies"] == []
    assert (await client.post("/auth/switch", headers=admin, json={"company_id": ""})).status_code == 403
