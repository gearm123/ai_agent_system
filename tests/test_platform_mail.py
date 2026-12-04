"""Lead and handoff emails: company SMTP, then platform SMTP, then Gmail, then none."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.companies import load_company, overlay
from app.core.handoff import pass_to_team
from app.db.models import Customer, CustomerConfig, CustomerConnection, Notification, User, Widget
from app.db.repositories import create_conversation, sync_agents
from app.queue.handlers import _send_channel
from tests.conftest import make_settings
from tests.test_staff_email import SEND_SCOPE

pytestmark = pytest.mark.parents()

PLATFORM = {"smtp_host": "smtp.platform.test", "smtp_from": "Platform <leads@platform.test>", "smtp_password": "pw"}


class FakeSmtp:
    sent: list[tuple[str, object]] = []

    def __init__(self, host, port, timeout=None):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        pass

    def send_message(self, message):
        self.sent.append((self.host, message))


@pytest.fixture
def smtp(monkeypatch) -> list:
    monkeypatch.setattr(FakeSmtp, "sent", [])
    monkeypatch.setattr("app.connectors.imap_smtp.smtplib.SMTP", FakeSmtp)
    return FakeSmtp.sent


@pytest.fixture
def gmail(monkeypatch) -> list:
    sent: list[str] = []
    monkeypatch.setattr("app.core.handoff.GmailClient.send", lambda self, *, to, subject, body, cc=None: sent.append(to))
    return sent


async def _lead(session, server, *, own: bool = False, contact: str = "", gmail_connected: bool = True) -> list[str]:
    """Hand a thread of company 'co' to its team and deliver the emails. Returns the channels used."""
    await sync_agents(session)
    session.add(Customer(id="co", name="קפה נועה, Ltd"))
    await session.flush()
    session.add(User(id="dana", customer_id="co", name="Dana", role="support", allowed_agents=[], email="dana@co.test"))
    if own:
        session.add(CustomerConfig(customer_id="co", smtp_host="smtp.own.test", smtp_from="bot@own.test"))
    if contact:
        session.add(Widget(company_id="co", public_key="pk", agent_name="customer-support", handoff_email=contact))
    if gmail_connected:
        session.add(CustomerConnection(customer_id="co", platform="google", refresh_token="token", scopes=SEND_SCOPE))
    await session.commit()
    conversation = await create_conversation(
        session, customer_id="co", agent_name="customer-support", user_id=None, trigger="chat", title=None
    )
    bound = overlay(server, await load_company(session, server, "co"))
    await pass_to_team(session, conversation, reason="refund", summary="Wants a refund.", settings=bound)
    rows = list((await session.execute(select(Notification))).scalars())
    for row in rows:
        await _send_channel(overlay(server, await load_company(session, server, "co")), row)
    return sorted(row.channel for row in rows)


@pytest.mark.asyncio
async def test_the_company_smtp_comes_first(session, smtp, gmail):
    await _lead(session, make_settings(**PLATFORM), own=True, contact="sales@co.test")
    [(host, message)] = smtp
    assert host == "smtp.own.test" and message["From"] == "bot@own.test" and message["Reply-To"] is None
    assert gmail == []


@pytest.mark.asyncio
async def test_the_platform_smtp_sends_as_the_company(session, smtp, gmail):
    await _lead(session, make_settings(**PLATFORM), contact="sales@co.test")
    [(host, message)] = smtp
    [sender] = message["From"].addresses
    assert host == "smtp.platform.test"
    assert (sender.display_name, sender.addr_spec) == ("קפה נועה, Ltd", "leads@platform.test")
    assert message["Reply-To"] == "sales@co.test"
    assert message.as_bytes()  # a non-ASCII name can be put on the wire
    assert gmail == []


@pytest.mark.asyncio
async def test_without_a_contact_email_there_is_no_reply_to(session, smtp, gmail):
    await _lead(session, make_settings(**PLATFORM))
    assert smtp[0][1]["Reply-To"] is None


@pytest.mark.asyncio
async def test_gmail_comes_after_both(session, smtp, gmail):
    await _lead(session, make_settings())
    assert smtp == [] and gmail == ["dana@co.test"]


@pytest.mark.asyncio
async def test_with_nothing_there_is_only_the_in_app_notice(session, smtp, gmail):
    assert await _lead(session, make_settings(), gmail_connected=False) == ["in_app"]
    assert smtp == [] and gmail == []
