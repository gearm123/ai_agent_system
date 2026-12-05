"""Background worker. Run with: python -m app.worker

On Render this is a Background Worker service. It polls the jobs table.
Approval execution, notifications, reminder delivery, and resumed agent
runs happen here, not inside an HTTP request.
"""

from __future__ import annotations

import asyncio
import logging
import os

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.loader import load_agents
from app.config import Settings, get_settings
from app.core.backup import enqueue_due_backup
from app.core.handoff import remind_unclaimed_handoffs
from app.core.registry import Registry
from app.db.models import Job, Reminder, utcnow
from app.db.session import make_engine, make_session_factory
from app.llm.gemini_client import GeminiClient
from app.logging_config import setup_logging
from app.memory import rss_mb
from app.queue.handlers import WorkerContext, dispatch
from app.queue.isolate import run_in_child, sync_in_child
from app.queue.jobs import (
    CHAT_KINDS,
    SIGNIN_EMAIL,
    SYNC_KNOWLEDGE,
    claim_chat_job,
    claim_job,
    fail_job,
    finish_job,
    release_stale,
    release_stale_syncs,
)
from app.queue.schedules import enqueue_due_schedules, ensure_sync_schedules
from app.tools import register_all

logger = logging.getLogger(__name__)


def build_context(settings: Settings) -> WorkerContext:
    registry = Registry()
    register_all(registry)
    agents = load_agents(registry)
    worker_id = os.environ.get("WORKER_ID") or f"worker-{os.getpid()}"
    return WorkerContext(
        settings=settings,
        registry=registry,
        gemini=GeminiClient(settings),
        agents=agents,
        worker_id=worker_id,
    )


WORKER_HEARTBEAT = "worker-heartbeat"
HEARTBEAT_SECONDS = 30
SIGNIN_POLL_SECONDS = 1
CHAT_POLL_SECONDS = 1
CHATS_AT_ONCE = 4


async def _touch_worker(session: AsyncSession, worker_id: str) -> None:
    now = utcnow()
    row = await session.get(Job, WORKER_HEARTBEAT)
    if row is None:
        session.add(
            Job(
                id=WORKER_HEARTBEAT,
                kind="worker_heartbeat",
                status="done",
                payload={},
                finished_at=now,
                locked_by=worker_id,
                run_after=now,
            )
        )
    else:
        row.status = "done"
        row.finished_at = now
        row.locked_by = worker_id
        row.error = None
    try:
        await session.commit()
    except IntegrityError:  # the other writer made the first row
        await session.rollback()


async def serve_heartbeat(factory: async_sessionmaker[AsyncSession], ctx: WorkerContext) -> None:
    """Beats beside the main loop, so a long sync does not look like a dead worker."""
    while True:
        try:
            async with factory() as session:
                await _touch_worker(session, ctx.worker_id)
        except Exception:
            logger.exception("Heartbeat failed.")
        await asyncio.sleep(HEARTBEAT_SECONDS)


async def run_once(factory: async_sessionmaker[AsyncSession], ctx: WorkerContext) -> bool:
    async with factory() as session:
        await release_stale(session, ctx.settings.worker_stale_seconds)
        await release_stale_syncs(session)
        await enqueue_due_reminders(session)
        await ensure_sync_schedules(session, ctx.settings)
        await enqueue_due_schedules(session, ctx.settings)
        await enqueue_due_backup(session, ctx.settings)
        await maybe_nudge_handoffs(session, ctx)
        job = await claim_job(session, ctx.worker_id)
    async with factory() as session:
        await _touch_worker(session, ctx.worker_id)
    if job is None:
        return False
    await _run_job(factory, ctx, job)
    return True


async def run_signin_email(factory: async_sessionmaker[AsyncSession], ctx: WorkerContext) -> bool:
    async with factory() as session:
        job = await claim_job(session, ctx.worker_id, SIGNIN_EMAIL)
    if job is None:
        return False
    await _run_job(factory, ctx, job)
    return True


async def serve_signin_emails(factory: async_sessionmaker[AsyncSession], ctx: WorkerContext) -> None:
    """Someone is waiting for these, so they do not queue behind a sync or an agent run."""
    while True:
        try:
            if await run_signin_email(factory, ctx):
                continue
        except Exception:
            logger.exception("Sign-in email loop failed.")
        await asyncio.sleep(SIGNIN_POLL_SECONDS)


async def run_chat_job(factory: async_sessionmaker[AsyncSession], ctx: WorkerContext) -> bool:
    async with factory() as session:
        job = await claim_chat_job(session, ctx.worker_id)
    if job is None:
        return False
    await _run_job(factory, ctx, job)
    return True


async def serve_chats(factory: async_sessionmaker[AsyncSession], ctx: WorkerContext) -> None:
    """Chat messages run beside the main loop: several chats at once, each chat in order."""
    running: set[asyncio.Task] = set()
    try:
        while True:
            try:
                async with factory() as session:
                    await release_stale(session, ctx.settings.worker_stale_seconds, CHAT_KINDS)
                while len(running) < CHATS_AT_ONCE:
                    async with factory() as session:
                        job = await claim_chat_job(session, ctx.worker_id)
                    if job is None:
                        break
                    task = asyncio.create_task(_run_job(factory, ctx, job))
                    running.add(task)
                    task.add_done_callback(running.discard)
            except Exception:
                logger.exception("Chat loop failed.")
            await asyncio.sleep(CHAT_POLL_SECONDS)
    finally:
        for task in list(running):
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)


async def _run_job(factory: async_sessionmaker[AsyncSession], ctx: WorkerContext, job: Job) -> None:
    logger.info("Job started kind=%s id=%s rss_mb=%s", job.kind, job.id, rss_mb())
    try:
        if job.kind == SYNC_KNOWLEDGE and ctx.isolate_syncs:
            await run_in_child(sync_in_child, ctx.settings, job.payload or {}, timeout=ctx.settings.sync_timeout_seconds)
        else:
            async with factory() as session:
                await dispatch(session, job, ctx)
        async with factory() as session:
            await finish_job(session, job.id)
        logger.info("Job finished kind=%s id=%s", job.kind, job.id)
    except Exception as exc:
        logger.exception("Job failed kind=%s id=%s", job.kind, job.id)
        async with factory() as session:
            await fail_job(session, job.id, str(exc))
    finally:
        logger.info("Job ended kind=%s id=%s rss_mb=%s", job.kind, job.id, rss_mb())


async def process_available(factory: async_sessionmaker[AsyncSession], ctx: WorkerContext, *, limit: int = 50) -> int:
    """Run queued jobs until the queue is empty. Tests and a manual drain use this."""
    count = 0
    while count < limit and await run_once(factory, ctx):
        count += 1
    return count


async def maybe_nudge_handoffs(session: AsyncSession, ctx: WorkerContext) -> None:
    """Check unclaimed handoffs about once a minute. Each threshold notifies once."""
    from datetime import timezone

    now = utcnow()
    previous = ctx.handoff_checked_at
    if previous is not None:
        if previous.tzinfo is None:
            previous = previous.replace(tzinfo=timezone.utc)
        if (now - previous).total_seconds() < 60:
            return
    ctx.handoff_checked_at = now
    await remind_unclaimed_handoffs(session, ctx.settings)


async def enqueue_due_reminders(session: AsyncSession) -> None:
    from app.queue.jobs import FIRE_REMINDER, enqueue

    now = utcnow()
    result = await session.execute(select(Reminder).where(Reminder.status == "pending"))
    due = []
    for reminder in result.scalars():
        due_at = reminder.due_at
        if due_at.tzinfo is None:
            from datetime import timezone

            due_at = due_at.replace(tzinfo=timezone.utc)
        if due_at <= now:
            due.append(reminder)
    if not due:
        return
    for reminder in due:
        reminder.status = "queued"
        await enqueue(
            session,
            FIRE_REMINDER,
            {"reminder_id": reminder.id},
            customer_id=reminder.customer_id,
            max_attempts=3,
            commit=False,
        )
    await session.commit()


async def serve(settings: Settings) -> None:
    setup_logging()
    ctx = build_context(settings)
    ctx.isolate_syncs = True
    engine = make_engine(settings)
    factory = make_session_factory(engine)
    logger.info("Worker started id=%s", ctx.worker_id)
    last_purge = 0.0
    signin = asyncio.create_task(serve_signin_emails(factory, ctx))
    chats = asyncio.create_task(serve_chats(factory, ctx))
    heartbeat = asyncio.create_task(serve_heartbeat(factory, ctx))
    try:
        while True:
            now = asyncio.get_running_loop().time()
            if now - last_purge > 3600:
                from app.core.run_log import purge_review_logs

                async with factory() as session:
                    await purge_review_logs(session, settings)
                last_purge = now
            worked = await run_once(factory, ctx)
            if not worked:
                await asyncio.sleep(max(0.2, settings.worker_poll_seconds))
    finally:
        signin.cancel()
        chats.cancel()
        heartbeat.cancel()
        await asyncio.gather(signin, chats, heartbeat, return_exceptions=True)
        await engine.dispose()


def main() -> None:
    asyncio.run(serve(get_settings()))


if __name__ == "__main__":
    main()
