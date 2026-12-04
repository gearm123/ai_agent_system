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
SIGNIN_EMAIL = "signin_email"


def claim_sql(dialect: str, kind: str | None = None) -> str:
    only = " AND kind = :kind" if kind else ""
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
        if kind:
            query = query.where(Job.kind == kind)
        result = await session.execute(query.order_by(Job.created_at).limit(1))
        job_id = result.scalar_one_or_none()
    if job_id is None:
        await session.rollback()
        return None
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


async def release_stale(session: AsyncSession, older_than_seconds: int) -> None:
    cutoff = utcnow() - timedelta(seconds=older_than_seconds)
    result = await session.execute(select(Job).where(Job.status == "running"))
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
