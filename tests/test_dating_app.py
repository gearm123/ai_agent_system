"""The /dating app: who may open it, what a browser extension may call, and copying the data to it."""

from __future__ import annotations

import sqlite3

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.companies.keys import issue_key
from app.db.models import (
    Base, Conversation, CustomerConfig, Draft, MemoryNote, Message, SkippedChat, User,
)
from app.db.repositories import save_customer
from app.staff.sessions import SESSION_HEADER, open_staff_session
from scripts import copy_dating_data

EXTENSION = "chrome-extension://abcdefgh"


async def _people(application):
    keys = {}
    async with application.state.session_factory() as session:
        for company, user in (("gil-personal", "gil"), ("other", "sam")):
            await save_customer(session, customer_id=company, name=company, agents=["dating-coach"], sources=["uploads"])
            session.add(User(id=user, customer_id=company, name=user, role="admin", email=f"{user}@x.test", active=True, allowed_agents=[]))
        session.add(MemoryNote(customer_id="gil-personal", agent_name="dating-coach", user_id="gil", key="Style: short", content="Keep it short"))
        session.add(MemoryNote(customer_id="gil-personal", agent_name="dating-coach", user_id="gil", key="Match tinder.com/chat/1", content="Noa likes hiking"))
        await session.commit()
        for company, user in (("gil-personal", "gil"), ("other", "sam")):
            keys[user] = await issue_key(session, company, user)
    return keys


@pytest.mark.asyncio
async def test_only_the_dating_company_gets_the_dating_app(api):
    client, application = api
    keys = await _people(application)
    mine = await client.get("/staff/dating", headers={"X-API-Key": keys["gil"]})
    assert mine.status_code == 200
    assert [note["content"] for note in mine.json()["style"]] == ["Keep it short"]
    assert mine.json()["cards"][0]["thread_key"] == "tinder.com/chat/1"
    assert (await client.get("/staff/dating", headers={"X-API-Key": keys["sam"]})).status_code == 403
    assert (await client.get("/staff/dating")).status_code == 401
    assert (await client.get("/dating/drafts")).status_code in (200, 503)


@pytest.mark.asyncio
async def test_extension_origin_is_allowed_on_the_runner_endpoints_only(api):
    client, _application = api
    headers = {"Origin": EXTENSION, "Access-Control-Request-Method": "POST"}
    for path in ("/assist", "/matches", "/matches/tinder.com/chat/1/thread", "/drafts", "/drafts/x/sent"):
        answer = await client.options(path, headers=headers)
        assert answer.status_code == 204 and answer.headers["access-control-allow-origin"] == EXTENSION, path
        assert "access-control-allow-credentials" not in answer.headers
    refused = await client.post("/assist", headers={"Origin": EXTENSION}, json={"thread_key": "a"})
    assert refused.status_code == 401 and refused.headers["access-control-allow-origin"] == EXTENSION
    for path in ("/staff/drafts", "/staff/dating", "/me", "/assistant"):
        assert "access-control-allow-origin" not in (await client.options(path, headers=headers)).headers, path
    web = await client.options("/assist", headers={**headers, "Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in web.headers


@pytest.mark.asyncio
async def test_a_platform_admin_gets_the_dating_app_without_changing_the_session(api):
    client, application = api
    await _people(application)
    async with application.state.session_factory() as session:
        for name, email in (("boss", "gil@x.test"), ("visitor", "visitor@x.test")):
            session.add(User(id=name, customer_id=None, name=name, role="platform_admin", email=email, active=True, allowed_agents=[]))
        await session.commit()
        boss = await open_staff_session(session, user_id="boss", customer_id="other", platform_admin=True)
        visitor = await open_staff_session(session, user_id="visitor", customer_id=None, platform_admin=True)
        sam = await open_staff_session(session, user_id="sam", customer_id="other", platform_admin=False)
    dating = {"X-Dating-App": "1"}

    # The platform admin with an account there sees that account's notes.
    mine = await client.get("/staff/dating", headers={**dating, SESSION_HEADER: boss})
    assert mine.status_code == 200 and [note["content"] for note in mine.json()["style"]] == ["Keep it short"]
    assert (await client.get("/me", headers={SESSION_HEADER: boss})).json()["company"]["id"] == "other"
    # One without an account there is let in, and sees none of another person's notes.
    other = await client.get("/staff/dating", headers={**dating, SESSION_HEADER: visitor})
    assert other.status_code == 200 and other.json()["style"] == []
    # The header gives nobody else anything.
    assert (await client.get("/staff/dating", headers={**dating, SESSION_HEADER: sam})).status_code == 403


def _database(path):
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    Base.metadata.create_all(engine)
    return engine


def test_copy_adds_once_and_dry_run_writes_nothing(tmp_path, monkeypatch, capsys):
    local, remote = _database(tmp_path / "local.db"), _database(tmp_path / "remote.db")
    with Session(local) as session:
        from app.agents.loader import agent_table_rows
        from app.db.models import Agent, Customer, CustomerAgent

        session.add(Agent(**next(row for row in agent_table_rows() if row["name"] == "dating-coach")))
        session.add(Customer(id="gil-personal", name="Gil Personal"))
        session.flush()
        session.add(CustomerAgent(customer_id="gil-personal", agent_name="dating-coach"))
        session.add(User(id="gil", customer_id="gil-personal", name="Gil", role="admin", email="gil@x.test", active=True, allowed_agents=[]))
        session.add(CustomerConfig(customer_id="gil-personal", dating_playbook="Be kind"))
        session.add(Conversation(id="c1", customer_id="gil-personal", agent_name="dating-coach", user_id="gil",
                                 thread_key="tinder.com/chat/1", match_thread=[{"mine": False, "text": "hi"}]))
        session.flush()
        session.add(Message(conversation_id="c1", seq=1, role="model", type="text", content={"text": "hey"}))
        session.add(MemoryNote(customer_id="gil-personal", agent_name="dating-coach", user_id="gil", key="Style: short", content="Short"))
        session.add(Draft(id="d1", company_id="gil-personal", user_id="gil", conversation_id="c1",
                          thread_key="tinder.com/chat/1", draft_text="hey", kind="reply", status="approved"))
        session.add(SkippedChat(company_id="gil-personal", user_id="gil", thread_key="tinder.com/chat/2", reason="old"))
        session.commit()
    local.dispose()

    def count(table):
        with sqlite3.connect(tmp_path / "remote.db") as db:
            return db.execute(f"select count(*) from {table}").fetchone()[0]

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'remote.db').as_posix()}")
    args = ["--source", str(tmp_path / "local.db"), "--company", "gil-personal"]
    copy_dating_data.main([*args, "--dry-run"])
    assert "drafts: 1" in capsys.readouterr().out and count("customers") == 0
    copy_dating_data.main(args)
    for table in ("customers", "users", "conversations", "messages", "memory_notes", "drafts", "skipped_chats"):
        assert count(table) == 1, table
    with Session(remote) as session:
        assert session.get(Draft, "d1").status == "check"
        assert session.get(CustomerConfig, "gil-personal").dating_playbook == "Be kind"
    capsys.readouterr()
    copy_dating_data.main(args)
    assert "nothing" in capsys.readouterr().out
    remote.dispose()
