"""Signed outbound webhooks. Events are queued where they happen and sent by the worker, never in a request."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time
from datetime import timedelta
from urllib.parse import urlsplit

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import WebhookDelivery, WebhookEndpoint, new_id, utcnow
from app.queue.jobs import DELIVER_WEBHOOK, enqueue
from app.security.crypto import decrypt_text
from app.tools.web import _is_public_url

logger = logging.getLogger(__name__)

TEST_EVENT = "webhook.test"
EVENTS = (
    "handoff.requested",
    "approval.requested",
    "approval.decided",
    "change.applied",
    "change.reverted",
    "conversation.closed",
    "lead.created",
)
TIMEOUT_SECONDS = 10
BACKOFF = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=2), timedelta(hours=6))
LOG_SIZE = 50


def new_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(32)


def signature(secret: str, timestamp: int, body: bytes) -> str:
    """The X-Webhook-Signature header: t=<unix>,v1=<HMAC-SHA256 hex of "<t>.<body>">."""
    digest = hmac.new(secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def verify(secret: str, header: str, body: bytes, *, tolerance: int | None = 300, now: float | None = None) -> bool:
    """What a receiver does with the header and the raw body."""
    parts = dict(item.split("=", 1) for item in header.split(",") if "=" in item)
    try:
        timestamp = int(parts["t"])
    except (KeyError, ValueError):
        return False
    if tolerance is not None and abs((now if now is not None else time.time()) - timestamp) > tolerance:
        return False
    return hmac.compare_digest(signature(secret, timestamp, body), f"t={timestamp},v1={parts.get('v1', '')}")


def url_problem(url: str) -> str:
    """Why this address cannot be used, or an empty string. Blocking: run it in a thread."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or not parts.hostname:
        return "Enter a full https address."
    if parts.username or parts.password:
        return "The address must not contain a user name or password."
    if not _is_public_url(url.strip()):
        return "This address is private, internal or does not resolve."
    return ""


async def emit(session: AsyncSession, company_id: str | None, event: str, data: dict) -> None:
    """Queue this event for each enabled endpoint that subscribed. Does nothing, and never raises, without one."""
    if not company_id:
        return
    try:
        found = await session.scalars(
            select(WebhookEndpoint).where(WebhookEndpoint.company_id == company_id, WebhookEndpoint.enabled.is_(True))
        )
        endpoints = [row for row in found if event in (row.events or [])]
        if not endpoints:
            return
        async with session.begin_nested():
            for endpoint in endpoints:
                await _queue(session, endpoint, event, data)
        await session.commit()
    except Exception:
        logger.error("Could not queue webhook event %s", event, exc_info=True)


async def _queue(session: AsyncSession, endpoint: WebhookEndpoint, event: str, data: dict) -> WebhookDelivery:
    delivery = WebhookDelivery(id=new_id(), endpoint_id=endpoint.id, event=event)
    delivery.payload = {
        "event": event,
        "id": delivery.id,
        "created_at": utcnow().isoformat(),
        "company_id": endpoint.company_id,
        "data": data,
    }
    session.add(delivery)
    await session.flush()
    await enqueue(session, DELIVER_WEBHOOK, {"delivery_id": delivery.id}, customer_id=endpoint.company_id, commit=False)
    old = await session.scalars(
        select(WebhookDelivery.id)
        .where(WebhookDelivery.endpoint_id == endpoint.id)
        .order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id)
        .offset(LOG_SIZE)
    )
    stale = list(old)
    if stale:
        await session.execute(delete(WebhookDelivery).where(WebhookDelivery.id.in_(stale)))
    return delivery


async def send_test(session: AsyncSession, endpoint: WebhookEndpoint) -> WebhookDelivery:
    delivery = await _queue(session, endpoint, TEST_EVENT, {"message": "This is a test webhook."})
    await session.commit()
    return delivery


def _body(payload: dict) -> bytes:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode()


async def deliver(session: AsyncSession, settings: Settings, delivery_id: str) -> None:
    """One attempt. A failure schedules the next one, or ends the delivery. Never raises."""
    delivery = await session.get(WebhookDelivery, delivery_id)
    if delivery is None or delivery.status != "pending" or delivery.payload is None:
        return
    endpoint = await session.get(WebhookEndpoint, delivery.endpoint_id)
    delivery.attempts += 1
    code, error = None, ""
    if endpoint is None:
        error = "The endpoint was removed."
    else:
        try:
            code, error = await _post(settings, endpoint, delivery)
        except Exception as exc:
            error = type(exc).__name__
    delivery.status_code = code
    if not error:
        delivery.status, delivery.error, delivery.payload = "success", "", None
    elif endpoint is None or delivery.attempts > len(BACKOFF):
        delivery.status, delivery.error, delivery.payload = "failed", error, None
    else:
        delivery.error = error
        await enqueue(
            session,
            DELIVER_WEBHOOK,
            {"delivery_id": delivery.id},
            customer_id=endpoint.company_id,
            run_after=utcnow() + BACKOFF[delivery.attempts - 1],
            commit=False,
        )
    await session.commit()


async def _post(settings: Settings, endpoint: WebhookEndpoint, delivery: WebhookDelivery) -> tuple[int | None, str]:
    if await asyncio.to_thread(url_problem, endpoint.url):  # checked again now: the name may point elsewhere
        return None, "The address is not allowed."
    payload = json.loads(json.dumps(delivery.payload))
    link = (payload.get("data") or {}).get("link")
    if isinstance(link, str) and link.startswith("/"):
        payload["data"]["link"] = settings.public_base_url.rstrip("/") + link
    body = _body(payload)
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "bot-system-webhooks/1",
        "X-Webhook-Id": delivery.id,
        "X-Webhook-Signature": signature(decrypt_text(settings, endpoint.secret_enc), int(time.time()), body),
    }
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
        response = await client.post(endpoint.url, content=body, headers=headers)
    if 200 <= response.status_code < 300:
        return response.status_code, ""
    return response.status_code, f"HTTP {response.status_code}"
