"""A staff user can stop a running agent."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select

from app.db.models import AgentRun, ToolCallRecord, User
from app.staff.sessions import SESSION_COOKIE, open_staff_session
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_api import _company


class HeldGemini(FakeGemini):
    """The first model call waits until released, then asks for a tool."""

    def __init__(self):
        super().__init__([text_response("This should not be called.")])
        self.held = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def generate(self, **kwargs):
        if not self.started.is_set():
            self.held += 1
            self.started.set()
            await self.release.wait()
            return call_response("calculate", {"expression": "1+1"})
        return await super().generate(**kwargs)


async def _sign_in(application, client, user_id: str, role: str) -> dict:
    async with application.state.session_factory() as session:
        if await session.get(User, user_id) is None:
            session.add(User(id=user_id, customer_id="plant", name=user_id, role=role,
                             email=f"{user_id}@example.com", active=True, allowed_agents=[]))
            await session.commit()
        raw = await open_staff_session(session, user_id=user_id, customer_id="plant", platform_admin=False)
    client.cookies.set(SESSION_COOKIE, raw)
    client.cookies.set("staff_csrf", "token")
    return {"X-CSRF-Token": "token"}


@pytest.mark.asyncio
async def test_a_stop_request_ends_the_run_before_the_next_step(api):
    client, application = api
    await _company(client, {"X-API-Key": "test-key"}, "plant", ["office-assistant"])
    headers = await _sign_in(application, client, "dana", "employee")
    gemini = application.state.gemini = HeldGemini()
    chat = (await client.post("/staff/conversations", headers=headers, json={"agent_name": "office-assistant"})).json()["id"]
    url = f"/staff/conversations/{chat}"
    running = asyncio.create_task(client.post(
        f"{url}/messages", headers=headers, json={"agent_name": "office-assistant", "message": "Add it up."}))
    try:
        await asyncio.wait_for(gemini.started.wait(), 10)

        await _sign_in(application, client, "eli", "employee")
        refused = await client.post(f"{url}/stop", headers=headers)
        assert refused.status_code == 404

        await _sign_in(application, client, "dana", "employee")
        async with asyncio.timeout(20):
            stopped = await client.post(f"{url}/stop", headers=headers)
        assert stopped.json() == {"stopping": True}
    finally:
        gemini.release.set()
    result = (await running).json()
    assert (result["status"], result["reply"]) == ("stopped", "Stopped.")
    assert gemini.held == 1 and not gemini.calls
    async with application.state.session_factory() as session:
        assert (await session.scalars(select(AgentRun.status))).all() == ["stopped"]
        assert (await session.scalars(select(ToolCallRecord.id))).all() == []
    messages = (await client.get(f"{url}/messages")).json()["messages"]
    assert [item["type"] for item in messages] == ["text", "function_call", "function_response", "notice"]
    assert (await client.post(f"{url}/stop", headers=headers)).json() == {"stopping": False}
