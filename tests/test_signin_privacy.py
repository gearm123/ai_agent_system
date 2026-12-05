"""What asking for a sign-in link answers, its limits, and that only the newest unused link or code works."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.db.models import Job, StaffLoginToken, User, Widget, utcnow
from app.db.session import make_session_factory
from app.queue.jobs import SIGNIN_EMAIL
from app.staff.login import MAGIC_MINUTES, issue_token, take_token
from app.widgets import CODE_MINUTES, store_login_code, take_login_code
from tests.support.factory import seed_companies

KNOWN, UNKNOWN = "dana@acme.test", "stranger@example.com"


async def _prepare(application, **smtp):
    application.state.settings = application.state.settings.model_copy(
        update=smtp or {"smtp_host": "smtp.platform.test", "smtp_from": "bot@platform.test"}
    )
    factory = make_session_factory(application.state.engine)
    async with factory() as session:
        await seed_companies(session)
    return factory


async def _count(factory, model) -> int:
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(model))


async def _mails(factory) -> int:
    async with factory() as session:
        return await session.scalar(select(func.count()).select_from(Job).where(Job.kind == SIGNIN_EMAIL))


async def _ask(client, email: str, ip: str = "203.0.113.1"):
    response = await client.post("/auth/email", json={"email": email}, headers={"X-Forwarded-For": ip})
    return response.status_code, response.json()


SENT = (200, {"status": "sent"})
UNREGISTERED = (200, {"status": "unregistered"})
LIMITED = (429, {"detail": "Too many attempts, try again in a few minutes."})


@pytest.mark.asyncio
async def test_known_and_unknown_emails_get_different_answers(api):
    client, application = api
    await _prepare(application)
    assert await _ask(client, KNOWN) == SENT
    assert await _ask(client, UNKNOWN) == UNREGISTERED


@pytest.mark.asyncio
async def test_an_inactive_user_is_not_registered(api):
    client, application = api
    factory = await _prepare(application)
    async with factory() as session:
        await session.execute(update(User).values(active=False))
        await session.commit()
    assert await _ask(client, KNOWN) == UNREGISTERED
    assert await _mails(factory) == 0


@pytest.mark.asyncio
async def test_without_smtp_nothing_is_sent_and_older_links_stay(api):
    client, application = api
    factory = await _prepare(application, smtp_host="")
    async with factory() as session:
        older = await issue_token(session, purpose="magic", email=KNOWN, minutes=MAGIC_MINUTES)
    assert await _ask(client, KNOWN) == SENT
    assert await _ask(client, UNKNOWN) == UNREGISTERED
    assert await _mails(factory) == 0
    async with factory() as session:
        assert await take_token(session, older, "magic") is not None


@pytest.mark.asyncio
async def test_an_unknown_email_gets_no_mail_token_or_account(api):
    client, application = api
    factory = await _prepare(application)
    users = await _count(factory, User)
    await _ask(client, UNKNOWN)
    assert await _count(factory, User) == users
    assert await _mails(factory) == 0
    assert await _count(factory, StaffLoginToken) == 0


@pytest.mark.asyncio
async def test_three_links_per_email_in_15_minutes(api):
    client, application = api
    factory = await _prepare(application)
    answers = [await _ask(client, KNOWN, ip=f"203.0.113.{number}") for number in range(5)]
    assert answers == [SENT] * 3 + [LIMITED] * 2
    assert await _mails(factory) == 3
    answers = [await _ask(client, UNKNOWN, ip=f"198.51.100.{number}") for number in range(4)]
    assert answers == [UNREGISTERED] * 3 + [LIMITED]


@pytest.mark.asyncio
async def test_ten_requests_per_ip_in_an_hour(api):
    client, application = api
    application.state.settings.render = True  # behind the proxy that appends the address
    factory = await _prepare(application)
    for number in range(10):
        await _ask(client, f"nobody{number}@example.com")
    assert await _ask(client, KNOWN) == LIMITED
    assert await _ask(client, UNKNOWN) == LIMITED
    assert await _mails(factory) == 0
    await _ask(client, KNOWN, ip="198.51.100.7")
    assert await _mails(factory) == 1


@pytest.mark.asyncio
async def test_a_link_works_once_and_expires(api):
    _client, application = api
    factory = await _prepare(application)
    assert MAGIC_MINUTES == 15
    async with factory() as session:
        raw = await issue_token(session, purpose="magic", email=KNOWN, minutes=MAGIC_MINUTES)
        assert await take_token(session, raw, "magic") is not None
        assert await take_token(session, raw, "magic") is None
        old = await issue_token(session, purpose="magic", email=KNOWN, minutes=MAGIC_MINUTES)
        await session.execute(update(StaffLoginToken).values(expires_at=utcnow() - timedelta(seconds=1)))
        await session.commit()
        assert await take_token(session, old, "magic") is None


@pytest.mark.asyncio
async def test_a_new_link_retires_older_unused_links(api):
    _client, application = api
    factory = await _prepare(application)
    async with factory() as session:
        other = await issue_token(session, purpose="magic", email=UNKNOWN, minutes=MAGIC_MINUTES)
        invite = await issue_token(session, purpose="invite", email=KNOWN, minutes=MAGIC_MINUTES)
        first = await issue_token(session, purpose="magic", email=KNOWN, minutes=MAGIC_MINUTES)
        second = await issue_token(session, purpose="magic", email=KNOWN.upper(), minutes=MAGIC_MINUTES)
        newest = await issue_token(session, purpose="magic", email=KNOWN, minutes=MAGIC_MINUTES)
        assert await take_token(session, first, "magic") is None
        assert await take_token(session, second, "magic") is None
        assert await take_token(session, newest, "magic") is not None
        assert await take_token(session, other, "magic") is not None
        assert await take_token(session, invite, "invite") is not None


@pytest.mark.asyncio
async def test_a_widget_code_works_once_and_retires_older_codes(api):
    _client, application = api
    factory = await _prepare(application)
    assert CODE_MINUTES == 10
    async with factory() as session:
        widget = Widget(
            company_id="acme_test", public_key="wk_test", agent_name="customer-support", allowed_origins=[],
            branding={}, greeting="", language="en", allow_guests=True, identity_secret_enc="", active=True,
        )
        session.add(widget)
        await session.commit()
        await store_login_code(session, widget, UNKNOWN, "111111")
        await store_login_code(session, widget, UNKNOWN, "222222")
        assert not await take_login_code(session, widget, UNKNOWN, "111111")
        assert await take_login_code(session, widget, UNKNOWN, "222222")
        assert not await take_login_code(session, widget, UNKNOWN, "222222")
        assert not await take_login_code(session, widget, UNKNOWN, "111111")
