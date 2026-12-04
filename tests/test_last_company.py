"""A platform admin lands in the company they last selected, and Platform has no borrowed company name."""

from __future__ import annotations

import pytest

from app.db.models import User
from app.db.session import make_session_factory
from app.staff.login import issue_token
from tests.support.factory import seed_companies

EMAIL = "root@platform.test"


async def _sign_in(client, factory) -> dict:
    client.cookies.clear()
    async with factory() as session:
        token = await issue_token(session, purpose="magic", email=EMAIL, minutes=5)
    result = (await client.post("/auth/consume", json={"token": token})).json()
    if result["status"] == "choose":
        body = {"choice_token": result["choice_token"], "company_id": ""}
        result = (await client.post("/auth/choose", json=body)).json()
    return result


async def _seed(application, *members: str):
    factory = make_session_factory(application.state.engine)
    async with factory() as session:
        await seed_companies(session)
        session.add(User(id="root", customer_id=None, name="Root", role="platform_admin", email=EMAIL, allowed_agents=[]))
        for company in members:
            session.add(User(id="m-" + company, customer_id=company, name="Root", role="manager", email=EMAIL, allowed_agents=[]))
        await session.commit()
    return factory


@pytest.mark.asyncio
async def test_the_last_selected_company_is_restored(api):
    client, application = api
    factory = await _seed(application)
    first = await _sign_in(client, factory)
    assert first["company"] is None and first["branding"]["name"] == ""
    headers = {"X-CSRF-Token": client.cookies["staff_csrf"]}
    await client.post("/auth/switch", headers=headers, json={"company_id": "beta_test"})
    await client.post("/auth/switch", headers=headers, json={"company_id": ""})
    again = await _sign_in(client, factory)
    assert again["company"]["id"] == "beta_test"
    assert (await client.get("/me")).json()["company"]["id"] == "beta_test"


@pytest.mark.asyncio
async def test_without_a_selection_the_first_company_they_belong_to(api):
    client, application = api
    factory = await _seed(application, "beta_test")
    assert (await _sign_in(client, factory))["company"]["id"] == "beta_test"
