"""Queue a knowledge sync as soon as a source is connected or its folders change."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Job, SourceSync, utcnow
from app.queue.jobs import SYNC_KNOWLEDGE, enqueue


async def request_sync(
    session: AsyncSession,
    customer_id: str,
    sources: list[str] | None = None,
    *,
    commit: bool = True,
) -> list[Job]:
    """Mark each source pending and enqueue sync_knowledge unless one is already queued.

    A missing source list syncs every source the company has enabled.
    One job is one source, so a failure in Drive does not block Uploads.
    """
    names = list(sources) if sources is not None else []
    if sources is None:
        from app.db.repositories import customer_source_names

        loaded = await customer_source_names(session, customer_id)
        names = list(loaded or [])
    jobs: list[Job] = []
    for source in dict.fromkeys(names):
        if not source:
            continue
        await _mark_pending(session, customer_id, source)
        if await _busy(session, customer_id, source):
            continue
        jobs.append(
            await enqueue(
                session,
                SYNC_KNOWLEDGE,
                {"customer_id": customer_id, "source": source},
                customer_id=customer_id,
                commit=False,
            )
        )
    if commit:
        await session.commit()
    else:
        await session.flush()
    return jobs


async def _mark_pending(session: AsyncSession, customer_id: str, source: str) -> None:
    row = await session.get(SourceSync, (customer_id, source))
    if row is not None and row.status == "running":
        return
    if row is None:
        row = SourceSync(customer_id=customer_id, source=source, status="pending", items=0, chunks=0, removed=0)
        session.add(row)
    row.status = "pending"
    row.error = None
    row.finished_at = None
    row.started_at = utcnow()
    await session.flush()


async def _busy(session: AsyncSession, customer_id: str, source: str) -> bool:
    result = await session.execute(
        select(Job).where(
            Job.kind == SYNC_KNOWLEDGE,
            Job.customer_id == customer_id,
            Job.status.in_(("queued", "running")),
        )
    )
    for job in result.scalars():
        payload = job.payload or {}
        job_source = payload.get("source")
        if not job_source or job_source == source:
            return True
    return False
