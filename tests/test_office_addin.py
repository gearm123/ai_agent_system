"""The Word and Excel task pane: manifest, pages, one-time code sign-in and framing headers."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.db.models import Customer, StaffLoginToken, User, utcnow
from app.db.repositories import save_customer, sync_agents
from app.staff.sessions import open_staff_session
from tests.fakes import FakeGemini, text_response
from tests.test_usage_limit import NOW, spend

NS = "{http://schemas.microsoft.com/office/appforoffice/1.1}"


async def _cookies(client, application, **user_fields) -> dict:
    """What the sign-in dialog has after signing in: the staff cookie and the CSRF pair."""
    async with application.state.session_factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=["office-assistant"], sources=[])
        fields = {"role": "admin", "allowed_agents": [], **user_fields}
        session.add(User(id="addin-user", customer_id="acme_test", name="Eve", email="eve@example.com", active=True, **fields))
        await session.commit()
        raw = await open_staff_session(session, user_id="addin-user", customer_id="acme_test", platform_admin=False)
    client.cookies.set("staff_session", raw)
    client.cookies.set("staff_csrf", "c" * 32)
    return {"X-CSRF-Token": "c" * 32}


async def _code(client, headers) -> str:
    response = await client.post("/addin/code", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["code"]


@pytest.mark.asyncio
async def test_manifest_is_well_formed(api):
    client, application = api
    application.state.settings.public_base_url = "https://staff.example.com/"
    response = await client.get("/addin/manifest.xml")
    assert response.status_code == 200 and "attachment" in response.headers["content-disposition"]
    root = ET.fromstring(response.content)
    assert root.findtext(NS + "Id") == application.state.settings.office_addin_id
    assert [host.get("Name") for host in root.find(NS + "Hosts")] == ["Document", "Workbook"]
    assert root.find(f"{NS}DefaultSettings/{NS}SourceLocation").get("DefaultValue") == "https://staff.example.com/addin/taskpane"
    values = [element.get("DefaultValue") for element in root.iter() if (element.get("DefaultValue") or "").startswith("http")]
    assert values and all(value.startswith("https://staff.example.com/") for value in values)
    for value in {value for value in values if value.endswith(".png")}:
        icon = await client.get(value.removeprefix("https://staff.example.com"))
        assert icon.status_code == 200 and icon.content.startswith(b"\x89PNG")


@pytest.mark.asyncio
async def test_pages_are_served_and_only_addin_may_be_framed_by_office(api):
    client, _ = api
    for path in ("/addin/taskpane", "/addin/login"):
        response = await client.get(path)
        assert response.status_code == 200
        assert "appsforoffice.microsoft.com/lib/1/hosted/office.js" in response.text
        policy = response.headers["content-security-policy"]
        assert policy.startswith("frame-ancestors 'self' ") and "https://*.officeapps.live.com" in policy
        assert " * " not in policy + " "
    for path in ("/app", "/app/chat", "/health", "/ui"):
        response = await client.get(path)
        assert "office" not in response.headers.get("content-security-policy", "")
    # The staff app is still its own page, without Office.js.
    assert "office.js" not in (await client.get("/app/chat")).text


@pytest.mark.asyncio
async def test_code_works_once_and_gives_a_session_for_the_same_user(api):
    client, application = api
    headers = await _cookies(client, application, allowed_agents=["office-assistant"])
    code = await _code(client, headers)
    client.cookies.clear()
    assert (await client.post("/addin/session", json={"code": "sl_wrong-code"})).status_code == 401
    first = await client.post("/addin/session", json={"code": code})
    assert first.status_code == 200
    assert (await client.post("/addin/session", json={"code": code})).status_code == 401
    pane = {"X-Staff-Session": first.json()["session_token"]}
    me = (await client.get("/me", headers=pane)).json()
    assert me["company"]["id"] == "acme_test" and me["user"]["role"] == "admin"
    agents = (await client.get("/staff/agents", headers=pane)).json()
    assert [agent["name"] for agent in agents] == ["office-assistant"]
    assert (await client.post("/addin/sign-out", headers=pane)).status_code == 200
    assert (await client.get("/staff/agents", headers=pane)).status_code == 401


@pytest.mark.asyncio
async def test_expired_code_is_refused(api):
    client, application = api
    code = await _code(client, await _cookies(client, application))
    async with application.state.session_factory() as session:
        await session.execute(
            update(StaffLoginToken).where(StaffLoginToken.purpose == "addin").values(expires_at=utcnow() - timedelta(seconds=1))
        )
        await session.commit()
    client.cookies.clear()
    assert (await client.post("/addin/session", json={"code": code})).status_code == 401


@pytest.mark.asyncio
async def test_signed_out_pane_cannot_call_staff_apis(api):
    client, application = api
    headers = await _cookies(client, application)
    assert (await client.post("/addin/code")).status_code == 403  # the dialog's request needs the CSRF token
    client.cookies.clear()
    assert (await client.post("/addin/code", headers=headers)).status_code == 401
    for path in ("/me", "/staff/agents", "/staff/conversations"):
        assert (await client.get(path)).status_code == 401
    async with application.state.session_factory() as session:
        assert not (await session.execute(select(StaffLoginToken))).scalars().all()


@pytest.mark.asyncio
async def test_the_usage_limit_applies_to_the_pane(api):
    client, application = api
    code = await _code(client, await _cookies(client, application))
    client.cookies.clear()
    pane = {"X-Staff-Session": (await client.post("/addin/session", json={"code": code})).json()["session_token"]}
    async with application.state.session_factory() as session:
        (await session.get(Customer, "acme_test")).monthly_limit_ils = 1
        await session.commit()
        await spend(session, 100, NOW, customer_id="acme_test")
    gemini = application.state.gemini = FakeGemini([text_response("should not be used")])
    chat = (await client.post("/staff/conversations", headers=pane, json={"agent_name": "office-assistant"})).json()
    sent = await client.post(
        f"/staff/conversations/{chat['id']}/messages", headers=pane, json={"agent_name": "office-assistant", "message": "hello"}
    )
    assert "monthly AI usage limit" in sent.text and gemini.calls == []
