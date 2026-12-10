"""Postgres job queue. SQLite claims one row at a time for local tests.

Production claims with SELECT … FOR UPDATE SKIP LOCKED so two workers
never take the same job. The web process inserts rows and returns.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import Job, SourceSync, utcnow
from app.security.crypto import encrypt_text

EXECUTE_APPROVAL = "execute_approval"
NOTIFY = "notify"
DELIVER_MESSAGE = "deliver_message"
FIRE_REMINDER = "fire_reminder"
RESUME_RUN = "resume_run"
SYNC_KNOWLEDGE = "sync_knowledge"
BACKUP_DATABASE = "backup_database"
DELIVER_WEBHOOK = "deliver_webhook"
SIGNIN_EMAIL = "signin_email"
TELEGRAM_UPDATE = "telegram_update"
TELEGRAM_SEND = "telegram_send"
WHATSAPP_UPDATE = "whatsapp_update"
WHATSAPP_SEND = "whatsapp_send"
META_UPDATE = "meta_update"
META_SEND = "meta_send"
SMS_UPDATE = "sms_update"
SMS_SEND = "sms_send"
LINE_UPDATE = "line_update"
LINE_SEND = "line_send"
SLACK_EVENT = "slack_event"
SLACK_ACTION = "slack_action"
SLACK_CARD = "slack_card"
TEAMS_EVENT = "teams_event"
TEAMS_ACTION = "teams_action"
TEAMS_CARD = "teams_card"
SEND_KINDS = {"telegram": TELEGRAM_SEND, "whatsapp": WHATSAPP_SEND, "messenger": META_SEND, "instagram": META_SEND, "sms": SMS_SEND, "line": LINE_SEND}
# Claimed only by the chat loop, so a message never waits behind a sync.
CHAT_KINDS = (TELEGRAM_UPDATE, TELEGRAM_SEND, WHATSAPP_UPDATE, WHATSAPP_SEND, META_UPDATE, META_SEND, SLACK_EVENT, SLACK_ACTION, SLACK_CARD, TEAMS_EVENT, TEAMS_ACTION, TEAMS_CARD, SMS_UPDATE, SMS_SEND, LINE_UPDATE, LINE_SEND)


def claim_sql(dialect: str, kind: str | None = None) -> str:
    chats = ", ".join(f"'{name}'" for name in CHAT_KINDS)
    only = " AND kind = :kind" if kind else f" AND kind NOT IN ({chats})"
    locking = "\n                FOR UPDATE SKIP LOCKED" if dialect == "postgresql" else ""
    return f"""
                SELECT id FROM jobs
                WHERE status = 'queued' AND run_after <= :now{only}
                ORDER BY created_at{locking}
                LIMIT 1
                """


async def enqueue(
    session: AsyncSession,
    kind: str,
    payload: dict,
    *,
    customer_id: str | None = None,
    run_after: datetime | None = None,
    max_attempts: int = 3,
    commit: bool = True,
) -> Job:
    job = Job(
        kind=kind,
        customer_id=customer_id,
        payload=payload,
        status="queued",
        attempts=0,
        max_attempts=max_attempts,
        run_after=run_after or utcnow(),
    )
    session.add(job)
    if commit:
        await session.commit()
        await session.refresh(job)
    else:
        await session.flush()
    return job


async def enqueue_signin_email(
    session: AsyncSession,
    settings: Settings,
    *,
    to: str,
    subject: str,
    body: str,
    company_id: str | None = None,
    html: str | None = None,
) -> None:
    """Queue a sign-in code, link or invitation. company_id sends through that company's SMTP.

    The body is encrypted: the jobs table must not hold a usable code or link.
    """
    payload = {"to": to, "subject": subject, "body": encrypt_text(settings, body), "company_id": company_id}
    if html:
        payload["html"] = encrypt_text(settings, html)
    await enqueue(session, SIGNIN_EMAIL, payload, customer_id=company_id)


async def claim_job(session: AsyncSession, worker_id: str, kind: str | None = None) -> Job | None:
    """The oldest job that is due, optionally of one kind only."""
    now = utcnow()
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        result = await session.execute(text(claim_sql(dialect, kind)), {"now": now, "kind": kind})
        job_id = result.scalar_one_or_none()
    else:
        query = select(Job.id).where(Job.status == "queued", Job.run_after <= now)
        query = query.where(Job.kind == kind if kind else Job.kind.not_in(CHAT_KINDS))
        result = await session.execute(query.order_by(Job.created_at).limit(1))
        job_id = result.scalar_one_or_none()
    if job_id is None:
        await session.rollback()
        return None
    return await _take(session, job_id, worker_id)


async def claim_chat_job(session: AsyncSession, worker_id: str) -> Job | None:
    """The next chat job whose chat is free. Each chat runs one job at a time, oldest first."""
    now = utcnow()
    rows = await session.execute(
        select(Job.id, Job.status, Job.run_after, Job.payload)
        .where(Job.kind.in_(CHAT_KINDS), Job.status.in_(("queued", "running")))
        .order_by(Job.status.desc(), Job.created_at, Job.id)
    )
    seen: set[str] = set()
    for job_id, status, run_after, payload in rows.all():
        chat = str((payload or {}).get("chat") or job_id)
        if chat in seen:
            continue
        seen.add(chat)  # this chat's running or oldest job; a retry that is still waiting holds the rest back
        if status == "queued" and _as_utc(run_after) <= now:
            return await _take(session, job_id, worker_id)
    await session.rollback()
    return None


async def _take(session: AsyncSession, job_id: str, worker_id: str) -> Job | None:
    now = utcnow()
    updated = await session.execute(
        update(Job)
        .where(Job.id == job_id, Job.status == "queued")
        .values(
            status="running",
            locked_at=now,
            locked_by=worker_id,
            attempts=Job.attempts + 1,
        )
    )
    if updated.rowcount != 1:
        await session.rollback()
        return None
    await session.commit()
    return await session.get(Job, job_id)


async def finish_job(session: AsyncSession, job_id: str) -> None:
    job = await session.get(Job, job_id)
    if job is None:
        return
    job.status = "done"
    job.error = None
    job.finished_at = utcnow()
    job.locked_at = None
    job.locked_by = None
    await session.commit()


async def fail_job(session: AsyncSession, job_id: str, error: str) -> None:
    job = await session.get(Job, job_id)
    if job is None:
        return
    job.error = error[:2000]
    job.locked_at = None
    job.locked_by = None
    if job.attempts >= job.max_attempts:
        job.status = "failed"
        job.finished_at = utcnow()
    else:
        job.status = "queued"
        job.run_after = utcnow() + timedelta(seconds=30 * job.attempts)
    await session.commit()


async def release_stale_syncs(session: AsyncSession) -> None:
    """A dead worker leaves a source marked running, which blocks the next refresh."""
    from app.knowledge.trigger import _busy

    result = await session.execute(select(SourceSync).where(SourceSync.status == "running"))
    changed = False
    for row in result.scalars():
        if await _busy(session, row.customer_id, row.source):
            continue
        row.status = "failed"
        row.error = "The worker stopped before this refresh finished."
        row.finished_at = utcnow()
        changed = True
    if changed:
        await session.commit()


async def release_stale(session: AsyncSession, older_than_seconds: int, kinds: tuple[str, ...] = ()) -> None:
    cutoff = utcnow() - timedelta(seconds=older_than_seconds)
    query = select(Job).where(Job.status == "running")
    if kinds:
        query = query.where(Job.kind.in_(kinds))
    result = await session.execute(query)
    changed = False
    for job in result.scalars():
        locked = _as_utc(job.locked_at)
        if locked is None or locked > cutoff:
            continue
        job.locked_at = None
        job.locked_by = None
        if job.attempts >= job.max_attempts:
            job.status = "failed"
            job.finished_at = utcnow()
            job.error = job.error or "The worker stopped before this job finished."
        else:
            job.status = "queued"
        changed = True
    if changed:
        await session.commit()


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value
