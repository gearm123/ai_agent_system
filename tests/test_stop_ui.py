"""The Stop button in a real browser, against a real server with a slow model. Skipped without Playwright and Edge."""

from __future__ import annotations

import asyncio
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from app.db.models import Base, User
from app.db.session import make_engine, make_session_factory
from app.main import create_app
from app.staff.sessions import SESSION_COOKIE, open_staff_session
from tests.conftest import make_settings
from tests.fakes import call_response

sync_api = pytest.importorskip("playwright.sync_api")


class SlowGemini:
    """Each model call waits until released, then asks for a tool."""

    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()

    async def generate(self, **kwargs):
        self.started.set()
        while not self.release.is_set():
            await asyncio.sleep(0.05)
        return call_response("calculate", {"expression": "1+1"})


def _in_own_loop(work):
    """Playwright's sync API and asyncio cannot share a thread."""
    result: list = []
    thread = threading.Thread(target=lambda: result.append(asyncio.run(work)))
    thread.start()
    thread.join()
    return result[0]


@pytest.fixture
def site(tmp_path):
    settings = make_settings(database_url=f"sqlite+aiosqlite:///{(tmp_path / 'ui.db').as_posix()}")

    async def schema():
        engine = make_engine(settings)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        await engine.dispose()
        return True

    _in_own_loop(schema())
    application = create_app(settings)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(application, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 20
    while not server.started:
        assert time.time() < deadline, "the server did not start"
        time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    saved = httpx.put(f"{base}/customers/plant", headers={"X-API-Key": "test-key"},
                      json={"name": "Plant", "agents": ["office-assistant"]})
    assert saved.status_code == 200

    async def sign_in():
        engine = make_engine(settings)
        async with make_session_factory(engine)() as session:
            session.add(User(id="dana", customer_id="plant", name="Dana", role="admin",
                             email="dana@example.com", active=True, allowed_agents=[]))
            await session.commit()
            raw = await open_staff_session(session, user_id="dana", customer_id="plant", platform_admin=False)
        await engine.dispose()
        return raw

    cookie = _in_own_loop(sign_in())
    gemini = application.state.gemini = SlowGemini()
    yield base, cookie, gemini
    gemini.release.set()
    server.should_exit = True
    thread.join(10)


@pytest.mark.parametrize("refresh", [False, True], ids=["same page", "after a refresh"])
def test_a_running_chat_can_be_stopped(site, refresh):
    base, cookie, gemini = site
    expect = sync_api.expect
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="msedge")
        except sync_api.Error as exc:
            pytest.skip(f"Edge is not available: {exc}")
        context = browser.new_context(locale="en-US")
        context.add_cookies([
            {"name": SESSION_COOKIE, "value": cookie, "url": base},
            {"name": "staff_csrf", "value": "token", "url": base},
        ])
        page = context.new_page()
        page.goto(f"{base}/app/chat")
        composer = page.locator(".composer textarea")
        expect(page.get_by_role("combobox")).to_have_value("office-assistant")
        composer.fill("Add it up.")
        composer.press("Enter")
        stop = page.get_by_role("button", name="Stop", exact=True)
        expect(stop).to_be_visible(timeout=10_000)
        assert gemini.started.wait(10), "the run did not reach the model"
        if refresh:
            page.reload()
            expect(page.locator(".bubble.user")).to_contain_text("Add it up.", timeout=10_000)
            expect(stop).to_be_visible(timeout=10_000)
            composer.fill("A second message")
            expect(page.get_by_role("button", name="Send", exact=True)).to_have_count(0)
        stop.click()
        expect(page.locator(".thinking")).to_contain_text("Stopping…")
        gemini.release.set()
        expect(page.get_by_text("Stopped.", exact=True)).to_be_visible(timeout=15_000)
        expect(stop).to_have_count(0)
        expect(page.locator(".thinking")).to_have_count(0)
        browser.close()
