"""Run every due job and return the jobs the worker touched."""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import Job
from app.worker import process_available


async def run_worker_until_idle(factory, ctx) -> list[Job]:
    async with factory() as session:
        before = {row.id for row in (await session.execute(select(Job.id))).scalars()}
    await process_available(factory, ctx)
    async with factory() as session:
        rows = list((await session.execute(select(Job))).scalars())
    return [row for row in rows if row.id not in before or row.status != "queued"]
