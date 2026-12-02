"""While one staff conversation is running, the others stay usable."""

from __future__ import annotations

import asyncio

import pytest

from app.db.models import User
from app.staff.sessions import SESSION_COOKIE, open_staff_session
from tests.fakes import FakeGemini, text_response
from tests.test_api import _company


class HeldGemini(FakeGemini):
    """The first model call waits until released; later calls answer at once."""

    def __init__(self, responses):
        super().__init__(responses)
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def generate(self, **kwargs):
        if not self.started.is_set():
            self.started.set()
            await self.release.wait()
            return text_response("Slow answer.")
        return await super().generate(**kwargs)


@pytest.mark.asyncio
async def test_other_chats_can_be_listed_read_and_used_during_a_run(api):
    client, application = api
    await _company(client, {"X-API-Key": "test-key"}, "plant", ["office-assistant"])
    async with application.state.session_factory() as session:
        session.add(User(id="dana", customer_id="plant", name="Dana", role="admin",
                         email="dana@example.com", active=True, allowed_agents=[]))
        await session.commit()
        raw = await open_staff_session(session, user_id="dana", customer_id="plant", platform_admin=False)
    client.cookies.set(SESSION_COOKIE, raw)
    client.cookies.set("staff_csrf", "token")
    headers = {"X-CSRF-Token": "token"}
    gemini = application.state.gemini = HeldGemini([text_response("Quick answer.")])

    async def new_chat() -> str:
        created = await client.post("/staff/conversations", headers=headers, json={"agent_name": "office-assistant"})
        assert created.status_code == 200
        return created.json()["id"]

    def send(chat: str, message: str):
        return client.post(f"/staff/conversations/{chat}/messages", headers=headers,
                           json={"agent_name": "office-assistant", "message": message})

    slow = await new_chat()
    running = asyncio.create_task(send(slow, "Take your time."))
    try:
        await asyncio.wait_for(gemini.started.wait(), 10)
        async with asyncio.timeout(20):
            other = await new_chat()
            listed = await client.get("/staff/conversations?agent=office-assistant")
            assert {slow, other} <= {item["id"] for item in listed.json()}
            during = await client.get(f"/staff/conversations/{slow}/messages")
            assert during.status_code == 200
            answered = await send(other, "Quick one.")
            assert answered.status_code == 200
            assert answered.json()["reply"] == "Quick answer."
        assert not running.done()
    finally:
        gemini.release.set()
    assert (await running).json()["reply"] == "Slow answer."
