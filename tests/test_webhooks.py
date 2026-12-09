"""Signed outbound webhooks: signing, who gets an event, retries, and what is never exposed."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from sqlalchemy import select, update

from app.core.handoff import pass_to_team
from app.core.webhooks import BACKOFF, EVENTS, emit, signature, url_problem, verify
from app.db.models import Conversation, Job, WebhookDelivery, WebhookEndpoint, utcnow
from app.worker import process_available
from tests.conftest import make_settings
from tests.test_worker import _ctx

ADMIN = {"X-API-Key": "test-key"}
URL = "https://93.184.216.34/hook"  # a public address, so no lookup is needed


async def _company(application, name: str = "acme") -> str:
    from app.db.models import Customer

    async with application.state.session_factory() as db:
        db.add(Customer(id=name, name=name))
        await db.commit()
    return name


async def _add(client, company: str, **body) -> dict:
    payload = {"url": URL, "events": ["approval.requested"], **body}
    response = await client.post(f"/webhooks/{company}", json=payload, headers=ADMIN)
    assert response.status_code == 200, response.text
    return response.json()


async def _drain(application) -> None:
    await process_available(application.state.session_factory, _ctx(application))


async def _deliveries(application) -> list[WebhookDelivery]:
    async with application.state.session_factory() as db:
        return list((await db.scalars(select(WebhookDelivery).order_by(WebhookDelivery.created_at))).all())


async def _due_now(application) -> None:
    async with application.state.session_factory() as db:
        await db.execute(update(Job).where(Job.status == "queued").values(run_after=utcnow()))
        await db.commit()


def test_the_signature_has_the_documented_format_and_verifies():
    body = b'{"event":"x"}'
    header = signature("whsec_abc", 1700000000, body)
    stamp, digest = header.split(",")
    assert stamp == "t=1700000000" and digest.startswith("v1=") and len(digest) == 3 + 64
    assert verify("whsec_abc", header, body, now=1700000100)
    assert not verify("whsec_abc", header, body + b" ", now=1700000100)  # a changed body
    assert not verify("other", header, body, now=1700000100)  # a wrong secret
    assert not verify("whsec_abc", header, body, now=1700009999)  # too old
    assert not verify("whsec_abc", "garbage", body)


@pytest.mark.parametrize("url", ["http://93.184.216.34/x", "https://127.0.0.1/x", "https://localhost/x", "https://10.0.0.5/x", "https://169.254.169.254/x", "https://u:p@93.184.216.34/x", "ftp://93.184.216.34/x"])
def test_non_https_and_private_addresses_are_refused(url):
    assert url_problem(url)


async def test_a_private_address_is_refused_by_the_api(api):
    client, application = api
    company = await _company(application)
    for url in ("https://127.0.0.1/hook", "http://93.184.216.34/hook"):
        response = await client.post(f"/webhooks/{company}", json={"url": url, "events": []}, headers=ADMIN)
        assert response.status_code == 400
    assert (await client.get(f"/webhooks/{company}", headers=ADMIN)).json()["endpoints"] == []


async def test_the_secret_is_shown_once_and_stored_encrypted(api):
    client, application = api
    company = await _company(application)
    created = await _add(client, company)
    secret = created["secret"]
    assert secret.startswith("whsec_")
    listed = (await client.get(f"/webhooks/{company}", headers=ADMIN)).json()
    assert secret not in json.dumps(listed) and "secret" not in listed["endpoints"][0]
    async with application.state.session_factory() as db:
        stored = (await db.scalar(select(WebhookEndpoint))).secret_enc
    assert secret not in stored and stored
    edited = await client.patch(f"/webhooks/{company}/{created['id']}", json={"enabled": False}, headers=ADMIN)
    assert secret not in edited.text
    rotated = (await client.post(f"/webhooks/{company}/{created['id']}/rotate", headers=ADMIN)).json()
    assert rotated["secret"] != secret
    assert secret not in (await client.get(f"/webhooks/{company}", headers=ADMIN)).text


async def test_an_event_queues_only_for_subscribed_enabled_endpoints(api):
    client, application = api
    company = await _company(application)
    other = await _company(application, "other")
    await _add(client, company)  # subscribed
    await _add(client, company, events=["handoff.requested"])  # other event
    await _add(client, company, enabled=False)  # disabled
    await _add(client, other)  # another company
    async with application.state.session_factory() as db:
        await emit(db, company, "approval.requested", {"approval_id": "a1"})
    rows = await _deliveries(application)
    assert [row.event for row in rows] == ["approval.requested"]
    payload = rows[0].payload
    assert set(payload) == {"event", "id", "created_at", "company_id", "data"}
    assert payload["id"] == rows[0].id and payload["company_id"] == company


async def test_a_delivery_is_signed_and_the_payload_is_dropped_after_success(api):
    client, application = api
    company = await _company(application)
    created = await _add(client, company)
    async with application.state.session_factory() as db:
        await emit(db, company, "approval.requested", {"approval_id": "a1", "link": "/app/approvals/a1"})
    with respx.mock:
        route = respx.post(URL).mock(return_value=httpx.Response(204))
        await _drain(application)
    request = route.calls.last.request
    delivery = (await _deliveries(application))[0]
    assert request.headers["X-Webhook-Id"] == delivery.id
    assert verify(created["secret"], request.headers["X-Webhook-Signature"], request.content)
    sent = json.loads(request.content)
    assert sent["data"]["link"].endswith("/app/approvals/a1") and sent["data"]["link"].startswith("http")
    assert (delivery.status, delivery.status_code, delivery.attempts, delivery.payload) == ("success", 204, 1, None)


async def test_a_failure_is_retried_with_backoff_and_then_succeeds(api):
    client, application = api
    company = await _company(application)
    await _add(client, company)
    async with application.state.session_factory() as db:
        await emit(db, company, "approval.requested", {"approval_id": "a1"})
    with respx.mock:
        route = respx.post(URL).mock(side_effect=[httpx.Response(500), httpx.ConnectError("down"), httpx.Response(200)])
        await _drain(application)
        first = (await _deliveries(application))[0]
        assert (first.status, first.status_code, first.attempts) == ("pending", 500, 1) and first.payload
        async with application.state.session_factory() as db:
            job = await db.scalar(select(Job).where(Job.status == "queued"))
            assert (job.run_after.replace(tzinfo=None) - utcnow().replace(tzinfo=None)).total_seconds() > 30
        await _due_now(application)
        await _drain(application)
        await _due_now(application)
        await _drain(application)
    last = (await _deliveries(application))[0]
    assert (last.status, last.status_code, last.attempts, last.payload) == ("success", 200, 3, None)
    assert route.call_count == 3


async def test_the_delivery_fails_for_good_after_the_last_retry(api):
    client, application = api
    company = await _company(application)
    await _add(client, company)
    async with application.state.session_factory() as db:
        await emit(db, company, "approval.requested", {"approval_id": "a1"})
    with respx.mock:
        route = respx.post(URL).mock(return_value=httpx.Response(503))
        for _ in range(len(BACKOFF) + 2):
            await _due_now(application)
            await _drain(application)
    row = (await _deliveries(application))[0]
    assert (row.status, row.status_code, row.attempts, row.payload) == ("failed", 503, len(BACKOFF) + 1, None)
    assert route.call_count == len(BACKOFF) + 1


async def test_the_test_event_is_sent_even_to_an_endpoint_without_subscriptions(api):
    client, application = api
    company = await _company(application)
    created = await _add(client, company, events=[], enabled=False)
    with respx.mock:
        route = respx.post(URL).mock(return_value=httpx.Response(200))
        shown = (await client.post(f"/webhooks/{company}/{created['id']}/test", headers=ADMIN)).json()
        assert route.call_count == 0  # queued, never sent inside the request
        assert shown["deliveries"][0]["event"] == "webhook.test"
        await _drain(application)
    assert json.loads(route.calls.last.request.content)["event"] == "webhook.test"
    log = (await client.get(f"/webhooks/{company}", headers=ADMIN)).json()["endpoints"][0]["deliveries"]
    assert log[0]["status"] == "success" and log[0]["status_code"] == 200


async def test_the_log_keeps_the_last_fifty(api):
    client, application = api
    company = await _company(application)
    await _add(client, company)
    for number in range(53):
        async with application.state.session_factory() as db:
            await emit(db, company, "approval.requested", {"n": number})
    assert len(await _deliveries(application)) == 50


@pytest.mark.parents("plant")
async def test_flows_are_unchanged_without_webhooks(session):
    conversation = Conversation(customer_id="plant", agent_name="office-assistant", user_id="buyer")
    session.add(conversation)
    await session.commit()
    await pass_to_team(session, conversation, reason="refund", summary="Wants a refund", settings=make_settings())
    assert conversation.handled_by == "human"
    assert (await session.scalars(select(WebhookDelivery))).all() == []
    assert (await session.scalars(select(Job).where(Job.kind == "deliver_webhook"))).all() == []


@pytest.mark.parents("plant")
async def test_a_handoff_queues_its_event_for_a_subscriber(session):
    session.add(WebhookEndpoint(company_id="plant", url=URL, events=["handoff.requested"], secret_enc="x"))
    conversation = Conversation(customer_id="plant", agent_name="office-assistant", user_id="buyer")
    session.add(conversation)
    await session.commit()
    await pass_to_team(session, conversation, reason="refund", summary="Wants a refund", settings=make_settings())
    row = (await session.scalars(select(WebhookDelivery))).one()
    assert row.event == "handoff.requested" and row.payload["data"]["conversation_id"] == conversation.id
    assert "summary" not in json.dumps(row.payload)


def test_the_event_list_is_the_documented_one():
    assert EVENTS == ("handoff.requested", "approval.requested", "approval.decided", "change.applied", "change.reverted", "conversation.closed", "lead.created")
