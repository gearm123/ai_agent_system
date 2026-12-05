"""Sync jobs in a child process, and what a sync refuses to download."""

from __future__ import annotations

import os
import time

import httpx
import pytest
import respx
from sqlalchemy import select

from app.db.models import Base, Job
from app.db.session import make_engine, make_session_factory
from app.queue.isolate import ChildFailed, run_in_child
from app.queue.jobs import SYNC_KNOWLEDGE, enqueue
from app.tools import site_crawl
from app.worker import build_context, process_available
from tests.conftest import make_settings


def _add(a, b):
    return a + b


def _boom():
    raise ValueError("no disk")


def _die():
    os._exit(7)


def _hang():
    time.sleep(120)


async def test_a_child_returns_its_result():
    assert await run_in_child(_add, 2, 3, timeout=60) == 5


@pytest.mark.parametrize("target, message", [(_boom, "ValueError: no disk"), (_die, "exit code 7")])
async def test_a_child_failure_is_raised_in_the_parent(target, message):
    with pytest.raises(ChildFailed, match=message):
        await run_in_child(target, timeout=60)


async def test_a_child_over_its_time_is_killed():
    started = time.monotonic()
    with pytest.raises(ChildFailed, match="timed out"):
        await run_in_child(_hang, timeout=1)
    assert time.monotonic() - started < 30


@pytest.mark.parametrize("payload, status", [({"customer_id": "nobody"}, "done"), ({}, "failed")])
async def test_the_worker_runs_a_sync_in_a_child(tmp_path, payload, status):
    settings = make_settings(database_url=f"sqlite+aiosqlite:///{(tmp_path / 'jobs.db').as_posix()}")
    engine = make_engine(settings)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = make_session_factory(engine)
    ctx = build_context(settings)
    ctx.isolate_syncs = True
    async with factory() as session:
        job_id = (await enqueue(session, SYNC_KNOWLEDGE, payload, max_attempts=1)).id
    await process_available(factory, ctx, limit=1)
    async with factory() as session:
        job = (await session.execute(select(Job).where(Job.id == job_id))).scalar_one()
    await engine.dispose()
    assert job.status == status, job.error


def test_media_and_large_files_are_not_opened():
    from app.knowledge.sync import MAX_FILE_BYTES, _select_reads

    def entry(name, mime, size):
        return {"meta": {"id": name, "name": name, "mimeType": mime, "size": str(size)}}

    plan = [
        entry("clip.txt", "video/mp4", 10),
        entry("photo.jpg", "image/jpeg", 10),
        entry("huge.pdf", "application/pdf", MAX_FILE_BYTES + 1),
        entry("fits.pdf", "application/pdf", MAX_FILE_BYTES),
    ]
    _select_reads(plan, {}, set())
    assert [item.get("skip_reason") for item in plan] == ["type", "type", "size", ""]


@respx.mock
async def test_a_page_request_skips_media_and_oversized_bodies(monkeypatch):
    monkeypatch.setattr(site_crawl, "_is_public_url", lambda url: True)
    monkeypatch.setattr(site_crawl, "DOWNLOAD_BYTES", 100)
    respx.get("https://shop.example/film").mock(return_value=httpx.Response(200, content=b"x" * 500, headers={"content-type": "video/mp4"}))
    respx.get("https://shop.example/big").mock(return_value=httpx.Response(200, text="x" * 500))
    async with httpx.AsyncClient() as client:
        film, _ = await site_crawl._get(client, "https://shop.example/film")
        big, reason = await site_crawl._get(client, "https://shop.example/big")
    assert film.content == b""
    assert big is None and "too large" in reason
