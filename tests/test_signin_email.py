"""Sign-in codes and links are queued by the web request and sent by the worker."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db.models import Customer, CustomerConfig, Job, Widget
from app.db.session import make_session_factory
from app.queue.handlers import WorkerContext
from app.queue.jobs import SIGNIN_EMAIL, enqueue
from app.worker import run_signin_email
from tests.support.factory import seed_companies
from tests.test_onboarding import _session

PLATFORM = {"smtp_host": "smtp.platform.test", "smtp_from": "bot@platform.test"}


@pytest.fixture
def sent(monkeypatch) -> list[dict]:
    mails: list[dict] = []

    def fake_send(self, *, to, subject, body, cc=None, html=None):
        mails.append({"host": self.settings.smtp_host, "to": to, "subject": subject, "body": body, "html": html})

    monkeypatch.setattr("app.channels.adapters.MailClient.send", fake_send)
    return mails


async def _prepare(application, **smtp):
    application.state.settings = application.state.settings.model_copy(update=smtp)
    factory = make_session_factory(application.state.engine)
    async with factory() as session:
        await seed_companies(session)
        if smtp:  # widget codes go through the company's own SMTP
            config = await session.get(CustomerConfig, "acme_test")
            config.smtp_host, config.smtp_from = "smtp.acme.test", "bot@acme.test"
        session.add(
            Widget(
                company_id="acme_test", public_key="wk_test", agent_name="customer-support", allowed_origins=["http://test"],
                branding={}, greeting="", language="en", allow_guests=True, identity_secret_enc="", active=True,
            )
        )
        await session.commit()
    ctx = WorkerContext(settings=application.state.settings, registry=None, gemini=None, agents={}, worker_id="test")
    return factory, ctx


async def _jobs(factory) -> list[Job]:
    async with factory() as session:
        return list((await session.execute(select(Job).where(Job.kind == SIGNIN_EMAIL))).scalars())


@pytest.mark.asyncio
async def test_the_staff_link_is_queued_and_the_worker_sends_it(api, sent):
    client, application = api
    factory, ctx = await _prepare(application, **PLATFORM)
    response = await client.post("/auth/email", json={"email": "dana@acme.test"})
    assert response.json() == {"status": "sent"}
    assert sent == []
    [job] = await _jobs(factory)
    assert "token=" not in job.payload["body"]
    assert await run_signin_email(factory, ctx)
    [mail] = sent
    assert (mail["host"], mail["to"], mail["subject"]) == ("smtp.acme.test", "dana@acme.test", "Your sign-in link")
    token = mail["body"].split("token=")[1].split()[0]
    assert (await client.post("/auth/consume", json={"token": token})).json()["status"] == "signed_in"


@pytest.mark.asyncio
async def test_the_widget_code_is_queued_and_the_worker_sends_it(api, sent):
    client, application = api
    factory, ctx = await _prepare(application, **PLATFORM)
    headers = {"Origin": "http://test"}
    response = await client.post("/public/widgets/wk_test/email-code", headers=headers, json={"email": "buyer@example.com"})
    assert response.json() == {"status": "sent"}
    assert sent == []
    assert await run_signin_email(factory, ctx)
    [mail] = sent
    assert (mail["host"], mail["to"], mail["subject"]) == ("smtp.acme.test", "buyer@example.com", "Your sign-in code")
    code = mail["body"].split("code is ")[1].split(".")[0]
    [job] = await _jobs(factory)
    assert job.status == "done" and "sign-in code" not in job.payload["body"]
    verified = await client.post(
        "/public/widgets/wk_test/email-verify", headers=headers, json={"email": "buyer@example.com", "code": code}
    )
    assert verified.status_code == 200


@pytest.mark.asyncio
async def test_without_smtp_nothing_is_queued(api, sent):
    client, application = api
    factory, _ctx = await _prepare(application)
    staff = await client.post("/auth/email", json={"email": "dana@acme.test"})
    widget = await client.post(
        "/public/widgets/wk_test/email-code", headers={"Origin": "http://test"}, json={"email": "buyer@example.com"}
    )
    assert staff.status_code == 200  # the staff answer never differs; see test_signin_privacy
    assert widget.status_code == 400
    assert await _jobs(factory) == []


@pytest.mark.asyncio
async def test_the_sign_in_lane_takes_only_sign_in_emails(api, sent):
    client, application = api
    factory, ctx = await _prepare(application, **PLATFORM)
    async with factory() as session:
        await enqueue(session, "sync_knowledge", {"customer_id": "acme_test"})
    assert not await run_signin_email(factory, ctx)
    await client.post("/auth/email", json={"email": "dana@acme.test"})
    assert await run_signin_email(factory, ctx)
    assert len(sent) == 1


async def _invite(client, application, email: str) -> str:
    admin = await _session(application, "boss", "admin", "acme_test")
    response = await client.post("/staff/users/invite", headers=admin, json={"email": email, "role": "staff"})
    assert response.status_code == 200
    return response.json()["link"]


@pytest.mark.asyncio
@pytest.mark.parametrize("language, subject, button", [
    ("en", "You've been invited to {} on Staff App", "Sign in"),
    ("he", "הוזמנתם להצטרף אל {} ב-Staff App", "התחברות"),
])
async def test_an_invite_is_emailed_in_the_companys_language(api, sent, language, subject, button):
    client, application = api
    factory, ctx = await _prepare(application, **PLATFORM)
    async with factory() as session:
        (await session.scalar(select(Widget))).language = language
        company = (await session.get(Customer, "acme_test")).name
        await session.commit()
    link = await _invite(client, application, "new@acme.test")
    assert sent == []
    [job] = await _jobs(factory)
    assert "token=" not in job.payload["body"] + job.payload["html"]
    assert await run_signin_email(factory, ctx)
    [mail] = sent
    assert (mail["host"], mail["to"], mail["subject"]) == ("smtp.acme.test", "new@acme.test", subject.format(company))
    assert link in mail["body"]
    assert f'href="{link}"' in mail["html"] and f">{button}</a>" in mail["html"]


@pytest.mark.asyncio
async def test_without_smtp_an_invite_is_only_logged(api, sent, caplog):
    client, application = api
    factory, _ctx = await _prepare(application)
    assert "token=" in await _invite(client, application, "new@acme.test")
    assert await _jobs(factory) == []
    assert "invitation email was not sent" in caplog.text
    assert "token=" not in caplog.text.split("invitation email was not sent")[1].splitlines()[0]

