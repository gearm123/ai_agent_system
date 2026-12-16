"""Opt-in agents stay off by default, and a note key replaces the earlier note."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.agents.loader import OPT_IN_AGENTS, load_agents
from app.core.context_builder import load_notes
from app.core.registry import Registry
from app.db.models import CustomerAgent, MemoryNote
from app.db.repositories import create_note
from app.tools import register_all
from app.tools.memory_tools import save_note
from scripts import bootstrap_company
from tests.conftest import make_settings
from tests.support.factory import seed_companies


@pytest.mark.asyncio
async def test_bootstrap_leaves_opt_in_agents_off(session, monkeypatch):
    class Same:
        async def __aenter__(self):
            return session

        async def __aexit__(self, *args):
            return False

    async def dispose():
        return None

    monkeypatch.setenv("BOOTSTRAP_COMPANY_NAME", "Fresh")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", "admin@fresh.test")
    monkeypatch.setenv("BOOTSTRAP_COMPANY_ID", "fresh")
    monkeypatch.setattr(bootstrap_company, "get_settings", make_settings)
    monkeypatch.setattr(bootstrap_company, "make_engine", lambda settings: SimpleNamespace(dispose=dispose))
    monkeypatch.setattr(bootstrap_company, "make_session_factory", lambda engine: Same)
    await bootstrap_company.main()
    rows = await session.execute(select(CustomerAgent.agent_name).where(CustomerAgent.customer_id == "fresh"))
    enabled = set(rows.scalars().all())
    assert "office-assistant" in enabled
    assert "dating-coach" in OPT_IN_AGENTS and not enabled & set(OPT_IN_AGENTS)
    registry = Registry()
    register_all(registry)
    assert "dating-coach" not in load_agents(registry)["orchestrator"].permissions.delegate_agents


@pytest.mark.asyncio
async def test_a_key_replaces_the_note_for_the_same_user_and_agent(session):
    await seed_companies(session)

    def context(user: str):
        return SimpleNamespace(session=session, customer_id="acme_test", agent_name="dating-coach", user_id=user)

    first = await save_note(context("dana"), "Match Noa: likes hiking.", scope="user", key="Match Noa")
    second = await save_note(context("dana"), "Match Noa: likes hiking, planning coffee.", scope="user", key="Match Noa")
    other = await save_note(context("ada"), "Match Noa: a different Noa.", scope="user", key="Match Noa")
    await save_note(context("dana"), "Plain note.", scope="user")
    await save_note(context("dana"), "Plain note.", scope="user")
    assert first["id"] == second["id"] != other["id"]
    contents = list((await session.execute(select(MemoryNote.content).where(MemoryNote.user_id == "dana"))).scalars())
    assert sorted(contents) == ["Match Noa: likes hiking, planning coffee.", "Plain note.", "Plain note."]


@pytest.mark.asyncio
async def test_style_notes_load_first_and_others_fill_the_limit(session):
    await seed_companies(session)

    written = iter(range(100))

    async def add(content: str):
        note = await create_note(
            session,
            customer_id="acme_test",
            agent_name="office-assistant",
            user_id=None,
            content=content,
            source="agent",
            created_by="office-assistant",
        )
        # The clock can give two quick writes the same time (about 16 ms steps on Windows), and the order is by time.
        note.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=next(written))
        await session.commit()

    await add("Style: short replies.")
    await add("Style: no emojis.")
    for number in range(5):
        await add(f"Card {number}")

    async def load(limit: int) -> list[str]:
        notes = await load_notes(
            session, customer_id="acme_test", agent_name="office-assistant", user_id="dana", message="", limit=limit
        )
        return [note.content for note in notes]

    assert await load(4) == ["Style: no emojis.", "Style: short replies.", "Card 4", "Card 3"]
    assert await load(1) == ["Style: no emojis.", "Style: short replies."]
