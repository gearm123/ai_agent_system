"""A company's extra instructions for all of its agents."""

from __future__ import annotations

import pytest

from app.db.models import User
from app.staff.sessions import open_staff_session
from tests.fakes import FakeGemini, text_response
from tests.test_change_decisions import _staff

RULE = "Never promise a delivery date."


async def _prompt(client, application, headers) -> str:
    application.state.gemini = FakeGemini([text_response("Hello.")])
    created = await client.post("/staff/conversations", headers=headers, json={"agent_name": "office-assistant"})
    url = f"/staff/conversations/{created.json()['id']}/messages"
    sent = await client.post(url, headers=headers, json={"agent_name": "office-assistant", "message": "Hi"})
    assert sent.status_code == 200
    return str(application.state.gemini.calls[0])


@pytest.mark.asyncio
async def test_extra_instructions_are_injected_only_when_set(api):
    client, application = api
    headers = await _staff(application)
    assert "Company instructions:" not in await _prompt(client, application, headers)
    saved = await client.put("/staff/settings", headers=headers, json={"extra_instructions": f"  {RULE}  "})
    assert saved.status_code == 200 and saved.json()["extra_instructions"] == RULE
    prompt = await _prompt(client, application, headers)
    assert "Company instructions:" in prompt and RULE in prompt and "write policy" in prompt
    cleared = await client.put("/staff/settings", headers=headers, json={"extra_instructions": ""})
    assert cleared.json()["extra_instructions"] == ""
    assert "Company instructions:" not in await _prompt(client, application, headers)


@pytest.mark.asyncio
async def test_the_length_limit_and_the_admin_role(api):
    client, application = api
    headers = await _staff(application)
    assert (await client.put("/staff/settings", headers=headers, json={"extra_instructions": "x" * 4000})).status_code == 200
    assert (await client.put("/staff/settings", headers=headers, json={"extra_instructions": "x" * 4001})).status_code == 422
    assert len((await client.get("/staff/settings", headers=headers)).json()["extra_instructions"]) == 4000
    async with application.state.session_factory() as session:
        session.add(User(id="sam", customer_id="acme_test", name="Sam", role="staff", allowed_agents=[]))
        await session.commit()
        token = await open_staff_session(session, user_id="sam", customer_id="acme_test", platform_admin=False)
    other = {"X-Staff-Session": token}
    assert (await client.get("/staff/settings", headers=other)).status_code == 403
    assert (await client.put("/staff/settings", headers=other, json={"extra_instructions": "y"})).status_code == 403
