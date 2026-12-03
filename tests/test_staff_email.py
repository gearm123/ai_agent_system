"""Staff handoff emails use SMTP, else the connected Gmail account, else only the in-app notice."""

import logging
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.handoff import pass_to_team, remind_unclaimed_handoffs
from app.db.models import Conversation, Customer, CustomerConnection, Notification, User, utcnow
from app.db.repositories import create_conversation
from app.queue.handlers import _send_channel
from tests.conftest import make_settings

pytestmark = pytest.mark.parents()

SEND_SCOPE = "openid https://www.googleapis.com/auth/gmail.send"


async def _hand_off(session, settings, *, scopes: str | None):
    session.add(Customer(id="co", name="Co"))
    await session.flush()
    for user_id in ("dana", "noa"):
        session.add(User(id=user_id, customer_id="co", name=user_id, role="support", allowed_agents=[], phone=f"{user_id}@co.test"))
    if scopes is not None:
        session.add(CustomerConnection(customer_id="co", platform="google", refresh_token="token", scopes=scopes))
    await session.commit()
    conversation = await create_conversation(
        session, customer_id="co", agent_name="customer-support", user_id=None, trigger="chat", title=None
    )
    await pass_to_team(session, conversation, reason="refund", summary="Wants a refund.", settings=settings)
    assert conversation.handled_by == "human"
    return list((await session.execute(select(Notification))).scalars())


@pytest.fixture
def mails(monkeypatch):
    sent: list[tuple[str, str]] = []

    def fake_smtp(self, *, to, subject, body, cc=None):
        sent.append(("smtp", to))

    def fake_gmail(self, *, to, subject, body, cc=None):
        sent.append(("gmail", to))

    monkeypatch.setattr("app.channels.adapters.MailClient.send", fake_smtp)
    monkeypatch.setattr("app.core.handoff.GmailClient.send", fake_gmail)
    return sent


async def _deliver(settings, rows):
    for row in rows:
        await _send_channel(settings, row)


@pytest.mark.asyncio
async def test_smtp_is_used_when_configured(session, mails):
    settings = make_settings(smtp_host="smtp.test", smtp_from="bot@co.test")
    rows = await _hand_off(session, settings, scopes=SEND_SCOPE)
    await _deliver(settings, rows)
    assert sorted(mails) == [("smtp", "dana@co.test"), ("smtp", "noa@co.test")]


@pytest.mark.asyncio
async def test_gmail_is_the_fallback_without_smtp(session, mails):
    settings = make_settings()
    rows = await _hand_off(session, settings, scopes=SEND_SCOPE)
    await _deliver(settings, rows)
    assert sorted(mails) == [("gmail", "dana@co.test"), ("gmail", "noa@co.test")]
    assert sorted(row.channel for row in rows) == ["email", "email", "in_app", "in_app"]


@pytest.mark.asyncio
@pytest.mark.parametrize("scopes", [None, "openid https://www.googleapis.com/auth/gmail.readonly"])
async def test_without_either_only_the_in_app_notice_remains(session, mails, caplog, scopes):
    settings = make_settings()
    with caplog.at_level(logging.WARNING, logger="app.core.handoff"):
        rows = await _hand_off(session, settings, scopes=scopes)
    await _deliver(settings, rows)
    assert mails == []
    assert [row.channel for row in rows] == ["in_app", "in_app"]
    assert len([r for r in caplog.records if "Staff email skipped" in r.getMessage()]) == 1


@pytest.mark.asyncio
async def test_a_company_with_only_an_admin_emails_the_admins_sign_in_address(session, mails):
    session.add(Customer(id="solo", name="Solo"))
    await session.flush()
    session.add(User(id="gil", customer_id="solo", name="Gil", role="admin", allowed_agents=[], email="gil@solo.test"))
    session.add(CustomerConnection(customer_id="solo", platform="google", refresh_token="token", scopes=SEND_SCOPE))
    await session.commit()
    conversation = await create_conversation(
        session, customer_id="solo", agent_name="customer-support", user_id=None, trigger="chat", title=None
    )
    settings = make_settings()
    await pass_to_team(session, conversation, reason="person", summary="Wants a person.", settings=settings)
    rows = list((await session.execute(select(Notification))).scalars())
    await _deliver(settings, rows)
    assert mails == [("gmail", "gil@solo.test")]


@pytest.mark.asyncio
async def test_waiting_reminders_reach_an_admin_only_company(session, mails):
    session.add(Customer(id="solo", name="Solo"))
    await session.flush()
    session.add(User(id="gil", customer_id="solo", name="Gil", role="admin", allowed_agents=[], email="gil@solo.test"))
    session.add(CustomerConnection(customer_id="solo", platform="google", refresh_token="token", scopes=SEND_SCOPE))
    await session.commit()
    conversation = await create_conversation(
        session, customer_id="solo", agent_name="customer-support", user_id=None, trigger="chat", title=None
    )
    conversation.handled_by = "human"
    conversation.escalated_at = utcnow() - timedelta(minutes=31)
    await session.commit()
    settings = make_settings()
    assert await remind_unclaimed_handoffs(session, settings) == 1
    assert await remind_unclaimed_handoffs(session, settings) == 0
    rows = list((await session.execute(select(Notification).where(Notification.channel == "email"))).scalars())
    assert [row.template for row in rows] == ["escalation_managers"]
    await _deliver(settings, rows)
    assert mails == [("gmail", "gil@solo.test")]


async def _waiting(session, age: timedelta, **fields) -> Conversation:
    session.add(Customer(id="co", name="Co"))
    await session.flush()
    for user_id, role in (("dana", "support"), ("mina", "manager")):
        session.add(User(id=user_id, customer_id="co", name=user_id, role=role, allowed_agents=[]))
    values = {"handled_by": "human", "escalated_at": utcnow() - age, **fields}
    conversation = Conversation(customer_id="co", agent_name="customer-support", **values)
    session.add(conversation)
    await session.commit()
    return conversation


async def _reminders(session) -> list[str]:
    await remind_unclaimed_handoffs(session, make_settings())
    rows = (await session.execute(select(Notification).order_by(Notification.created_at))).scalars()
    return [row.template for row in rows]


@pytest.mark.asyncio
async def test_no_reminders_for_handoffs_older_than_a_day(session):
    await _waiting(session, timedelta(hours=24, minutes=1))
    assert await _reminders(session) == []


@pytest.mark.asyncio
async def test_a_late_first_check_sends_only_the_latest_stage(session):
    await _waiting(session, timedelta(hours=23))
    assert await _reminders(session) == ["escalation_managers"]
    assert await _reminders(session) == ["escalation_managers"]


@pytest.mark.asyncio
async def test_each_stage_is_sent_once(session):
    conversation = await _waiting(session, timedelta(minutes=16))
    assert await _reminders(session) == ["escalation_unclaimed"]
    assert await _reminders(session) == ["escalation_unclaimed"]
    conversation.escalated_at = utcnow() - timedelta(minutes=31)
    await session.commit()
    assert await _reminders(session) == ["escalation_unclaimed", "escalation_managers"]
    assert await _reminders(session) == ["escalation_unclaimed", "escalation_managers"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields", [{"assigned_to": "dana"}, {"handled_by": "agent"}, {"handled_by": "closed"}]
)
async def test_no_reminders_once_claimed_returned_or_closed(session, fields):
    await _waiting(session, timedelta(minutes=31), **fields)
    assert await _reminders(session) == []
