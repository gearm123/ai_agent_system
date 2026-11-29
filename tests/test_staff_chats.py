"""Deleting a staff chat removes its rows. Clearing chats also removes memory notes."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db.models import AgentRun, Conversation, MemoryNote, Message
from app.db.repositories import (
    add_message,
    create_conversation,
    create_run,
    delete_owned_chats,
    delete_owned_conversation,
)
from tests.support.factory import seed_companies


@pytest.mark.asyncio
async def test_one_chat_is_deleted_and_the_other_stays(session):
    await seed_companies(session)
    kept = await create_conversation(
        session, customer_id="acme_test", agent_name="office-assistant", user_id="dana", trigger="chat", title="keep"
    )
    gone = await create_conversation(
        session, customer_id="acme_test", agent_name="office-assistant", user_id="dana", trigger="chat", title="gone"
    )
    child = await create_conversation(
        session,
        customer_id="acme_test",
        agent_name="invoice-clerk",
        user_id="dana",
        trigger="delegation",
        title="child",
        parent_conversation_id=gone.id,
    )
    run = await create_run(
        session, customer_id="acme_test", agent_name="office-assistant", conversation_id=gone.id, trigger="chat"
    )
    await add_message(session, conversation_id=gone.id, run_id=run.id, role="user", type="text", content={"text": "hi"})
    session.add(
        MemoryNote(customer_id="acme_test", agent_name="office-assistant", user_id="dana", content="Dana prefers email.")
    )
    await session.commit()

    assert await delete_owned_conversation(
        session, customer_id="acme_test", user_id="other", conversation_id=gone.id
    ) is False
    assert await delete_owned_conversation(
        session, customer_id="acme_test", user_id="dana", conversation_id=gone.id
    ) is True

    assert await session.get(Conversation, gone.id) is None
    assert await session.get(Conversation, child.id) is None
    assert await session.get(Conversation, kept.id) is not None
    assert (await session.execute(select(Message).where(Message.conversation_id == gone.id))).scalars().all() == []
    assert await session.get(AgentRun, run.id) is None
    notes = (await session.execute(select(MemoryNote))).scalars().all()
    assert [note.content for note in notes] == ["Dana prefers email."]


@pytest.mark.asyncio
async def test_clearing_chats_removes_notes_for_that_company(session):
    await seed_companies(session)
    await create_conversation(
        session, customer_id="acme_test", agent_name="office-assistant", user_id="dana", trigger="chat", title="one"
    )
    await create_conversation(
        session, customer_id="beta_test", agent_name="office-assistant", user_id="beta-user", trigger="chat", title="theirs"
    )
    session.add(MemoryNote(customer_id="acme_test", agent_name="office-assistant", user_id=None, content="Shared."))
    session.add(MemoryNote(customer_id="acme_test", agent_name="office-assistant", user_id="support-acme", content="Noa's note."))
    session.add(MemoryNote(customer_id="beta_test", agent_name="office-assistant", user_id="beta-user", content="Beta."))
    await session.commit()

    result = await delete_owned_chats(session, customer_id="acme_test", user_id="dana")
    assert result["conversations"] == 1
    assert result["notes"] == 1
    remaining = (await session.execute(select(MemoryNote).order_by(MemoryNote.content))).scalars().all()
    assert [note.content for note in remaining] == ["Beta.", "Noa's note."]
    left = (await session.execute(select(Conversation))).scalars().all()
    assert [item.customer_id for item in left] == ["beta_test"]
