"""Google write tools against a fake Google API: approval, history, visitors, scopes."""

from __future__ import annotations

import base64
from email import message_from_bytes, policy
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

from app.connectors.gmail import GmailClient
from app.connectors.google_calendar import CalendarClient
from app.core.approvals import execute_approval, summarize_action
from app.core.changes import summarize_change
from app.core.registry import Registry
from app.core.runner import run_agent
from app.core.write_paths import GOOGLE_WRITE_TOOLS
from app.db.models import Approval, ChangeRecord, CustomerConnection
from app.oauth.flow import GOOGLE_SOURCES
from app.tools import google_write
from tests.conftest import make_settings
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_runner import agent_with

pytestmark = pytest.mark.parents("plant")


@pytest.fixture
def google(monkeypatch):
    api = MagicMock()
    messages = api.users().messages()
    messages.get().execute.return_value = {"threadId": "t1", "payload": {"headers": [
        {"name": "From", "value": "Dana <dana@x.test>"}, {"name": "To", "value": "me@x.test, lee@x.test"},
        {"name": "Cc", "value": "sam@x.test"}, {"name": "Subject", "value": "Quote"},
        {"name": "Message-ID", "value": "<m1@x.test>"},
    ]}}
    api.users().getProfile().execute.return_value = {"emailAddress": "me@x.test"}
    api.users().drafts().create().execute.return_value = {"id": "d1"}
    api.events().insert().execute.return_value = {"id": "ev1"}
    api.reset_mock()
    for client in (GmailClient, CalendarClient):
        monkeypatch.setattr(client, "configured", lambda self: True)
        monkeypatch.setattr(client, "_build", lambda self, scopes: api)
        monkeypatch.setattr(client, "close", lambda self: None)
    return api


async def _run(session, *calls, user_id="staff-1"):
    registry = Registry()
    google_write.register(registry)
    agent = agent_with(*GOOGLE_WRITE_TOOLS, max_steps=10)
    gemini = FakeGemini([*(call_response(name, args, f"g{i}") for i, (name, args) in enumerate(calls)), text_response("Waiting.")])
    settings = make_settings(timezone="Asia/Jerusalem")
    result = await run_agent(
        session=session, agent=agent, settings=settings, registry=registry, gemini=gemini,
        agents={"office-assistant": agent}, conversation_id=None, customer_id="plant", user_id=user_id,
        message="Do it", task=None, context=None, trigger="chat",
    )

    async def approve():
        done = []
        for approval_id in result.pending_approvals:
            approval = await session.get(Approval, approval_id)
            done.append(await execute_approval(session, approval, decided_by="dana", registry=registry,
                                               settings=settings, gemini=gemini, agents={"office-assistant": agent}))
        return done

    return result, gemini, approve


def _mail(raw: str):
    return message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)


@pytest.mark.asyncio
async def test_reply_all_and_draft_wait_for_approval_and_are_logged(session, google):
    result, _gemini, approve = await _run(
        session,
        ("gmail_reply_email", {"message_id": "m1", "body": "Thanks", "reply_all": True}),
        ("gmail_create_draft", {"to": "a@x.test", "subject": "Hi", "body": "Draft"}),
    )
    assert len(result.pending_approvals) == 2
    assert not google.users().messages().send.called and not google.users().drafts().create.called
    assert [done.status for done in await approve()] == ["executed", "executed"]
    sent = google.users().messages().send.call_args.kwargs["body"]
    reply = _mail(sent["raw"])
    assert sent["threadId"] == "t1" and reply["Subject"] == "Re: Quote" and reply["In-Reply-To"] == "<m1@x.test>"
    assert reply["To"] == "Dana <dana@x.test>" and reply["Cc"] == "lee@x.test, sam@x.test"
    draft = google.users().drafts().create.call_args.kwargs["body"]
    assert _mail(draft["message"]["raw"])["To"] == "a@x.test"
    changes = (await session.scalars(select(ChangeRecord))).all()
    assert len(changes) == 2 and not any(row.reversible or row.revert_path for row in changes)
    assert {summarize_change(row) for row in changes} == {"reply sent to message m1", "email draft for a@x.test: Hi"}


@pytest.mark.asyncio
async def test_calendar_create_update_cancel(session, google):
    result, _gemini, approve = await _run(
        session,
        ("google_calendar_create_event", {"subject": "Kickoff", "start": "2026-12-10T10:00:00", "end": "2026-12-10T11:00:00", "attendees": "a@x.test"}),
        ("google_calendar_update_event", {"event_id": "ev1", "location": "Room 2"}),
        ("google_calendar_cancel_event", {"event_id": "ev1"}),
    )
    assert len(result.pending_approvals) == 3 and not google.events().insert.called
    assert all(done.status == "executed" for done in await approve())
    created = google.events().insert.call_args.kwargs
    assert created["body"]["start"] == {"dateTime": "2026-12-10T10:00:00", "timeZone": "Asia/Jerusalem"}
    assert created["body"]["attendees"] == [{"email": "a@x.test"}] and created["sendUpdates"] == "all"
    assert google.events().patch.call_args.kwargs["body"] == {"location": "Room 2"}
    assert google.events().delete.call_args.kwargs == {"calendarId": "primary", "eventId": "ev1", "sendUpdates": "all"}


@pytest.mark.asyncio
async def test_an_old_connection_is_told_to_reconnect(session, google):
    old = "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/calendar.readonly"
    session.add(CustomerConnection(customer_id="plant", platform="google", refresh_token="r", scopes=old))
    await session.commit()
    _result, _gemini, approve = await _run(
        session,
        ("gmail_create_draft", {"to": "a@x.test", "subject": "Hi", "body": "Draft"}),
        ("google_calendar_cancel_event", {"event_id": "ev1"}),
    )
    for done in await approve():
        assert done.status == "failed" and "Reconnect Google" in done.result["error"]
    assert not google.events().delete.called and not google.users().drafts().create.called


@pytest.mark.asyncio
async def test_visitors_are_not_offered_the_tools(session, google):
    _result, gemini, _approve = await _run(session, user_id=None)
    assert not {spec.name for spec in gemini.calls[0]["declarations"]} & set(GOOGLE_WRITE_TOOLS)


def test_cards_and_consent_scopes():
    card = summarize_action("google_calendar_create_event", {"subject": "Kickoff", "attendees": "a@x.test", "body": "Agenda"})
    assert card.startswith("Create Google calendar event") and "a@x.test" in card and "Agenda" in card
    assert "Reply to all" in summarize_action("gmail_reply_email", {"message_id": "m1", "body": "Hi", "reply_all": True})
    assert "https://www.googleapis.com/auth/gmail.compose" in GOOGLE_SOURCES["gmail"]
    assert "https://www.googleapis.com/auth/calendar.events" in GOOGLE_SOURCES["google_calendar"]
