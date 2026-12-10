"""The agent beside the owner on a shared number: sync, known contacts, echoes and the answer rules. Fake Meta."""

from __future__ import annotations

import time
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.channels import chat as shared
from app.channels import whatsapp
from app.channels.deliver import push_external
from app.db.models import Conversation, Job, Message, WhatsAppContact, WhatsAppNumber, utcnow
from tests.fakes import text_response
from tests.test_meta_platform import ADMIN, _session
from tests.test_whatsapp_signup import (
    CUSTOMER, PHONE, _connect, _count, _drain, _event, _jobs, _row, _value, graph,  # noqa: F401
)

ANSWER = "We sell chairs"
FRIEND = "972521111111"


def _sent(graph) -> list[tuple[str, str]]:
    return [(payload["to"], payload["text"]["body"]) for _m, _path, payload, _t in graph if payload.get("type") == "text"]


async def _on(api, graph, **rules):
    client, application, _done = await _connect(api)
    await client.put("/whatsapp/acme_test/answers", json={"answers": True}, headers=ADMIN)
    await _rules(client, **{"delay_minutes": 0, **rules})
    graph.clear()
    return client, application


async def _rules(client, **changes):
    body = {"who": "new", "delay_minutes": 2, "quiet_hours": 12,
            "outside_hours": {"enabled": False, "days": [0, 1, 2, 3, 4], "from": "09:00", "to": "17:00"}, **changes}
    saved = await client.put("/whatsapp/acme_test/rules", json=body, headers=ADMIN)
    assert saved.status_code == 200, saved.text
    return saved.json()


def _meta(**value) -> dict:
    return {"messaging_product": "whatsapp", "metadata": {"phone_number_id": PHONE}, **value}


async def _echo(client, message_id: str, text: str = "I'll call you", to: str = CUSTOMER):
    message = {"from": "972500000000", "to": to, "id": message_id, "timestamp": str(int(time.time())),
               "type": "text", "text": {"body": text}}
    assert (await _event(client, _meta(message_echoes=[message]), "smb_message_echoes")).status_code == 200


async def _history(client, phone: str, text: str = "private words", progress: int = 100):
    message = {"from": phone, "id": "wamid.old", "timestamp": str(int(time.time()) - 86400), "type": "text",
               "text": {"body": text}, "history_context": {"status": "READ"}}
    part = {"metadata": {"phase": 0, "chunk_order": 1, "progress": progress},
            "threads": [{"id": phone, "messages": [message]}]}
    assert (await _event(client, _meta(history=[part]), "history")).status_code == 200


async def _contact(application, phone: str = CUSTOMER) -> WhatsAppContact | None:
    async with application.state.session_factory() as session:
        return await session.scalar(select(WhatsAppContact).where(WhatsAppContact.phone == phone))


async def _lines(application) -> list[tuple[str, str, str]]:
    async with application.state.session_factory() as session:
        rows = await session.scalars(select(Message).order_by(Message.created_at, Message.seq))
        return [(row.role, row.type, str(row.content.get("text") or "")) for row in rows]


async def _conversation(application) -> str:
    async with application.state.session_factory() as session:
        return await session.scalar(select(Conversation.id))


async def test_sync_is_requested_on_connect_and_shown(api, graph):
    client, application, _done = await _connect(api)
    asked = [(path, payload["sync_type"]) for _m, path, payload, _t in graph if "smb_app_data" in path]
    assert asked == [(f"{PHONE}/smb_app_data", "smb_app_state_sync"), (f"{PHONE}/smb_app_data", "history")]
    shown = (await client.get("/whatsapp/acme_test", headers=ADMIN)).json()
    assert (shown["sync"]["contacts"]["state"], shown["sync"]["history"]["state"]) == ("requested", "requested")
    assert shown["rules"] == {"who": "new", "delay_minutes": 2, "quiet_hours": 12, "known_on_reply": False,
        "outside_hours": {"enabled": False, "days": [0, 1, 2, 3, 4], "from": "09:00", "to": "17:00"}}
    async with application.state.session_factory() as session:  # connected before this was asked
        await session.execute(update(WhatsAppNumber).values(sync=None))
        await session.commit()
    assert (await client.get("/whatsapp/acme_test", headers=ADMIN)).json()["sync"] is None


async def test_a_failed_sync_request_keeps_the_connection(api, graph, monkeypatch):
    working = whatsapp.call

    async def call(token, method, path, payload=None):
        if "smb_app_data" in path:
            raise whatsapp.WhatsAppError("no")
        return await working(token, method, path, payload)

    monkeypatch.setattr(whatsapp, "call", call)
    _client, application, _done = await _connect(api)
    assert (await _row(application)).sync == {"contacts": {"state": "failed"}, "history": {"state": "failed"}}


async def test_history_marks_contacts_known_and_stores_no_text(api, graph):
    client, application, _done = await _connect(api)  # the agent is still off
    await _history(client, FRIEND, progress=40)
    assert (await _row(application)).sync["history"] == {
        **(await _row(application)).sync["history"], "state": "receiving", "progress": 40}
    await _history(client, FRIEND)
    contact = await _contact(application, FRIEND)
    assert contact.known and contact.last_at and not contact.name
    assert (await _row(application)).sync["history"]["state"] == "done"
    assert await _count(application, Message) == 0 and await _count(application, Conversation) == 0
    assert await _count(application, Job, Job.payload.is_not(None), Job.kind == "whatsapp_update") == 0


async def test_declined_history(api, graph):
    client, application, _done = await _connect(api)
    await _event(client, _meta(history=[{"errors": [{"code": 2593109}]}]), "history")
    assert (await _row(application)).sync["history"]["state"] == "declined"


async def test_contacts_sync_marks_known_with_names(api, graph):
    client, application, _done = await _connect(api)
    add = {"type": "contact", "action": "add", "contact": {"full_name": "Dana Levi", "phone_number": FRIEND}}
    await _event(client, _meta(state_sync=[add]), "smb_app_state_sync")
    contact = await _contact(application, FRIEND)
    assert (contact.known, contact.name) == (True, "Dana Levi")
    assert (await _row(application)).sync["contacts"]["state"] == "done"
    remove = {"type": "contact", "action": "remove", "contact": {"phone_number": FRIEND}}
    await _event(client, _meta(state_sync=[remove]), "smb_app_state_sync")
    contact = await _contact(application, FRIEND)
    assert (contact.known, contact.name) == (True, "")


async def test_an_echo_is_recorded_once_and_starts_the_quiet_period(api, graph):
    client, application = await _on(api, graph)
    await _echo(client, "wamid.e1")
    await _echo(client, "wamid.e1")  # delivered twice
    await _drain(application)
    assert await _lines(application) == [("staff", "text", "I'll call you")]
    chat = await _conversation(application)
    staff = await _session(application, "sam", "support", "acme_test")
    shown = (await client.get(f"/conversations/{chat}", headers=staff)).json()
    assert shown["messages"][0]["content"]["author_name"] == "Owner (phone)"
    assert (await _contact(application)).owner_replied_at

    await _event(client, _value("wamid.1"))
    ctx = await _drain(application, text_response(ANSWER))
    assert not ctx.gemini.calls and not graph  # no reply and no read mark
    assert (await _lines(application))[-1] == ("user", "text", "hi")

    async with application.state.session_factory() as session:  # the quiet period ends
        await session.execute(update(WhatsAppContact).values(owner_replied_at=utcnow() - timedelta(hours=13)))
        await session.commit()
    await _event(client, _value("wamid.2"))
    ctx = await _drain(application, text_response(ANSWER))
    assert _sent(graph) == [(CUSTOMER, ANSWER)]
    assert "Owner (phone)" in str(ctx.gemini.calls[0])  # her reply is context


@pytest.mark.parametrize("quiet_hours", [12, 0])
async def test_a_delayed_reply_is_cancelled_by_an_echo(api, graph, quiet_hours):
    client, application = await _on(api, graph, delay_minutes=2, quiet_hours=quiet_hours)
    await _event(client, _value("wamid.1"))
    ctx = await _drain(application, text_response(ANSWER))
    assert not ctx.gemini.calls and await _jobs(application) == 1  # still waiting

    await _echo(client, "wamid.e1")
    ctx = await _drain(application, text_response(ANSWER))
    assert not ctx.gemini.calls and not graph
    assert [line[0] for line in await _lines(application)] == ["user", "staff"]


async def test_a_reply_is_not_sent_when_the_owner_answers_while_it_is_written(api, graph, monkeypatch):
    client, application = await _on(api, graph, quiet_hours=0)
    written = shared.visitor_reply

    async def slow(*args, **kwargs):
        reply = await written(*args, **kwargs)
        await _echo(client, "wamid.e1")
        return reply

    monkeypatch.setattr(shared, "visitor_reply", slow)
    await _event(client, _value("wamid.1"))
    await _drain(application, text_response(ANSWER))
    assert not _sent(graph)


async def test_a_delayed_reply_is_sent_once_for_several_messages(api, graph):
    client, application = await _on(api, graph, delay_minutes=2)
    await _event(client, _value("wamid.1"))
    await _event(client, _value("wamid.2"))
    async with application.state.session_factory() as session:
        await session.execute(update(Job).where(Job.status == "queued").values(run_after=utcnow()))
        await session.commit()
    await _drain(application, text_response(ANSWER))
    assert _sent(graph) == [(CUSTOMER, ANSWER)]


async def test_only_new_contacts_or_everyone(api, graph):
    client, application = await _on(api, graph)
    await _history(client, CUSTOMER)
    await _event(client, _value("wamid.1"))
    ctx = await _drain(application, text_response(ANSWER))
    assert not ctx.gemini.calls and not graph

    await _rules(client, who="all", delay_minutes=0)
    await _event(client, _value("wamid.2"))
    await _drain(application, text_response(ANSWER))
    assert _sent(graph) == [(CUSTOMER, ANSWER)]


async def test_a_new_contact_keeps_getting_answers(api, graph):
    client, application = await _on(api, graph)
    for number in ("1", "2"):
        await _event(client, _value(f"wamid.{number}"))
        await _drain(application, text_response(ANSWER))
    assert len(_sent(graph)) == 2


@pytest.mark.parametrize("known_on_reply", [False, True])
async def test_the_owners_reply_makes_the_contact_known_only_when_asked(api, graph, known_on_reply):
    client, application = await _on(api, graph, quiet_hours=0, known_on_reply=known_on_reply)
    await _echo(client, "wamid.e1")
    await _drain(application)
    assert (await _contact(application)).known is known_on_reply
    await _event(client, _value("wamid.1"))
    await _drain(application, text_response(ANSWER))
    assert _sent(graph) == ([] if known_on_reply else [(CUSTOMER, ANSWER)])


async def test_staff_can_mark_unknown_again_until_the_next_reply(api, graph):
    client, application = await _on(api, graph, quiet_hours=0, known_on_reply=True)
    await _echo(client, "wamid.e1")
    await _drain(application)
    staff = await _session(application, "sam", "support", "acme_test")
    path = f"/conversations/{await _conversation(application)}/whatsapp-contact"
    assert (await client.put(path, json={"known": False}, headers=staff)).json()["known"] is False
    await _event(client, _value("wamid.1"))
    await _drain(application, text_response(ANSWER))
    assert _sent(graph) == [(CUSTOMER, ANSWER)]
    await _echo(client, "wamid.e2")
    await _drain(application)
    assert (await client.get(path, headers=staff)).json()["known"] is True


async def test_outside_hours_only(api, graph):
    all_day = {"days": [0, 1, 2, 3, 4, 5, 6], "from": "00:00", "to": "00:00"}
    client, application = await _on(api, graph, outside_hours={"enabled": True, **all_day})
    await _event(client, _value("wamid.1"))
    await _drain(application, text_response(ANSWER))
    assert not graph
    await _rules(client, delay_minutes=0, outside_hours={"enabled": True, **all_day, "days": []})
    await _event(client, _value("wamid.2"))
    await _drain(application, text_response(ANSWER))
    assert _sent(graph) == [(CUSTOMER, ANSWER)]


async def test_staff_see_the_chat_and_set_known_and_agent_off(api, graph):
    client, application = await _on(api, graph)
    await _echo(client, "wamid.e1")
    await _drain(application)
    chat = await _conversation(application)
    staff = await _session(application, "sam", "support", "acme_test")
    listed = (await client.get("/inbox/whatsapp", headers=staff)).json()
    assert [(row["id"], row["title"]) for row in listed] == [(chat, f"+{CUSTOMER}")]
    path = f"/conversations/{chat}/whatsapp-contact"
    assert (await client.get(path, headers=staff)).json()["known"] is False
    saved = await client.put(path, json={"agent_off": True}, headers=staff)
    assert saved.status_code == 200 and saved.json()["agent_off"] is True
    async with application.state.session_factory() as session:  # past the quiet period
        await session.execute(update(WhatsAppContact).values(owner_replied_at=None))
        await session.commit()
    await _event(client, _value("wamid.1"))
    await _drain(application, text_response(ANSWER))
    assert not graph

    await client.put(path, json={"agent_off": False, "known": True}, headers=staff)
    await _event(client, _value("wamid.2"))
    await _drain(application, text_response(ANSWER))
    assert not graph  # marked known by hand
    await client.put(path, json={"known": False}, headers=staff)
    await _history(client, CUSTOMER)  # a later sync does not override the mark
    await _event(client, _value("wamid.3"))
    await _drain(application, text_response(ANSWER))
    assert _sent(graph) == [(CUSTOMER, ANSWER)]


async def test_the_toggle_off_means_no_reply_and_nothing_is_sent_unprompted(api, graph):
    client, application = await _on(api, graph, who="all")
    await _event(client, _value("wamid.1"))
    await _drain(application, text_response(ANSWER))
    chat = await _conversation(application)
    graph.clear()
    async with application.state.session_factory() as session:
        with pytest.raises(RuntimeError, match="unprompted"):
            await push_external(await session.get(Conversation, chat), "reminder", session=session,
                                settings=application.state.settings)
    await client.put("/whatsapp/acme_test/answers", json={"answers": False}, headers=ADMIN)
    await _event(client, _value("wamid.2"))
    await _echo(client, "wamid.e1")
    ctx = await _drain(application, text_response(ANSWER))
    assert not ctx.gemini.calls and not graph


async def test_disconnect_forgets_the_contacts(api, graph):
    client, application, _done = await _connect(api)
    await _history(client, FRIEND)
    assert (await client.delete("/whatsapp/acme_test", headers=ADMIN)).status_code == 200
    assert await _count(application, WhatsAppContact) == 0
