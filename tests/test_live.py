"""Live run for company gil_test.

Run with: pytest -m live -s

If that company has no Google refresh token, the test opens the consent
window. You click Allow once. The callback stores the token, and the same
test then syncs Drive, Gmail, and Calendar and asks the office assistant
one question. Each source catalogs a short recent slice and embeds only the
items it reads. Stopping the test removes that partial catalog. A later run
starts empty and reuses the saved Google token.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import webbrowser
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select

from app.agents.loader import load_agents
from app.config import get_settings
from app.core.registry import Registry
from app.core.runner import run_agent
from app.db.models import (
    Base,
    CustomerConfig,
    CustomerConnection,
    IndexedItem,
    Job,
    KnowledgeChunk,
    SourceItem,
    SourceMap,
    SourceSync,
    User,
)
from app.db.repositories import save_customer, sync_agents
from app.db.session import make_engine, make_session_factory
from app.knowledge.sync import sync_customer
from app.llm.gemini_client import GeminiClient
from app.queue.jobs import SYNC_KNOWLEDGE
from app.tools import register_all

pytestmark = pytest.mark.live

COMPANY = "gil_test"
USER_ID = "gil"
GOOGLE_SOURCES = ["drive", "gmail", "google_calendar"]
WAIT_SECONDS = 180
SECRET_KEYS = ("token", "secret", "password", "authorization", "api_key", "embedding", "vector")


def _live_selected(request) -> bool:
    expr = (request.config.getoption("markexpr") or "").strip()
    if re.search(r"not\s+live", expr):
        return False
    return bool(re.search(r"(^|\s)live($|\s)", expr))


def _redact(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(part in lowered for part in SECRET_KEYS):
                cleaned[key] = "[redacted]"
            else:
                cleaned[key] = _redact(item, secrets)
        return cleaned
    if isinstance(value, list):
        return [_redact(item, secrets) for item in value[:40]]
    if isinstance(value, str):
        text = value
        for secret in secrets:
            if secret:
                text = text.replace(secret, "[redacted]")
        if len(text) > 1200:
            return text[:1200] + "…"
        return text
    return value


def _dump(title: str, payload: Any, secrets: list[str]) -> None:
    print(f"\n===== {title} =====")
    print(json.dumps(_redact(payload, secrets), ensure_ascii=False, indent=2, default=str))


def _part_text(part: Any) -> str:
    text = getattr(part, "text", None)
    if text:
        return text
    call = getattr(part, "function_call", None)
    if call is not None and getattr(call, "name", None):
        return f"call {call.name} {dict(getattr(call, 'args', None) or {})}"
    response = getattr(part, "function_response", None)
    if response is not None:
        return f"result {getattr(response, 'name', '')}"
    return ""


def _contents_text(contents: list[Any]) -> list[dict]:
    rows = []
    for item in contents or []:
        parts = [_part_text(part) for part in (getattr(item, "parts", None) or [])]
        rows.append({"role": getattr(item, "role", ""), "parts": [part for part in parts if part]})
    return rows


class RecordingGemini:
    """Real Gemini, with each request and reply printed and counted."""

    def __init__(self, inner: GeminiClient, secrets: list[str], budget: int) -> None:
        self.inner = inner
        self.secrets = secrets
        self.budget = budget
        self.used = 0
        self.calls: list[dict] = []

    async def generate(self, **kwargs):
        preview = {
            "model": kwargs.get("model"),
            "system_instruction": kwargs.get("system_instruction"),
            "contents": _contents_text(kwargs.get("contents") or []),
            "tools": [spec.name for spec in (kwargs.get("declarations") or [])],
        }
        _dump("Gemini request", preview, self.secrets)
        response = await self.inner.generate(**kwargs)
        usage = getattr(response, "usage_metadata", None)
        prompt = int(getattr(usage, "prompt_token_count", 0) or 0)
        output = int(getattr(usage, "candidates_token_count", 0) or 0)
        self.used += prompt + output
        reply = getattr(response, "text", None) or ""
        calls = []
        for candidate in getattr(response, "candidates", None) or []:
            for part in getattr(getattr(candidate, "content", None), "parts", None) or []:
                call = getattr(part, "function_call", None)
                if call is not None and getattr(call, "name", None):
                    calls.append(call.name)
                if getattr(part, "text", None):
                    reply = part.text
        _dump(
            "Gemini response",
            {"text": reply, "tool_calls": calls, "prompt_tokens": prompt, "output_tokens": output, "used": self.used},
            self.secrets,
        )
        if self.used > self.budget:
            raise RuntimeError(f"Live token budget exceeded ({self.used} > {self.budget}).")
        self.calls.append(preview)
        return response

    async def embed(self, text: str, task_type: str | None = None):
        return await self.inner.embed(text, task_type=task_type)

    async def structured_extract(self, **kwargs):
        _dump("Gemini extract", {"model": kwargs.get("model"), "prompt": kwargs.get("prompt"), "has_file": bool(kwargs.get("data"))}, self.secrets)
        result = await self.inner.structured_extract(**kwargs)
        _dump("Gemini extract result", result, self.secrets)
        return result


async def _rows(session) -> dict:
    listed = {}
    for table in Base.metadata.sorted_tables:
        result = await session.execute(select(table))
        listed[table.name] = [dict(row._mapping) for row in result]
    return listed


async def _ensure_company(session) -> None:
    await sync_agents(session)
    names = [
        "office-assistant",
        "knowledge-base",
        "executive-briefing",
        "email-triage",
        "invoice-clerk",
        "collections",
        "procurement-quotes",
        "sales-quote-drafter",
        "customer-support",
        "contract-assistant",
        "orchestrator",
    ]
    await save_customer(session, customer_id=COMPANY, name="Gil Test", agents=names, sources=GOOGLE_SOURCES)
    connection = await session.get(CustomerConnection, (COMPANY, "google"))
    email = (connection.account_email or "").strip().lower() if connection is not None else ""
    user = await session.get(User, USER_ID)
    if user is None:
        session.add(
            User(
                id=USER_ID,
                customer_id=COMPANY,
                name="Gil",
                role="admin",
                email=email or None,
                allowed_agents=[],
                active=True,
            )
        )
    elif email and not user.email:
        user.email = email
    config = await session.get(CustomerConfig, COMPANY)
    if config is None:
        config = CustomerConfig(customer_id=COMPANY)
        session.add(config)
    config.drive_scope = "all"
    config.company_api_mode = "off"
    await session.commit()


async def _connected(session) -> CustomerConnection | None:
    row = await session.get(CustomerConnection, (COMPANY, "google"))
    if row is None or not row.refresh_token or row.status == "needs_reconnect":
        return None
    return row


async def _sign_in(settings) -> None:
    base = settings.public_base_url.rstrip("/")
    async with httpx.AsyncClient(timeout=30) as client:
        health = await client.get(f"{base}/health")
        health.raise_for_status()
        started = await client.post(
            f"{base}/customers/{COMPANY}/connections/google",
            headers={"X-API-Key": settings.api_key},
            json={"sources": GOOGLE_SOURCES},
        )
    if started.status_code == 400 and "OAuth" in started.text:
        raise RuntimeError(
            "The API on port 8000 does not have the OAuth client yet. Restart it so it reloads .env, then run this test again."
        )
    started.raise_for_status()
    url = started.json()["url"]
    print("\nOpening the Google Allow window. Choose the Drive account and click Allow.")
    print(url)
    webbrowser.open(url)


async def _clear_index(factory) -> None:
    """Drop this company's catalog, embeddings, and queued syncs."""
    async with factory() as session:
        for model in (SourceItem, KnowledgeChunk, IndexedItem, SourceMap, SourceSync):
            await session.execute(
                delete(model).where(model.customer_id == COMPANY, model.source.in_(GOOGLE_SOURCES))
            )
        await session.execute(delete(Job).where(Job.customer_id == COMPANY, Job.kind == SYNC_KNOWLEDGE))
        await session.commit()


@pytest.mark.asyncio
async def test_gil_drive_signs_in_then_runs(request):
    if not _live_selected(request):
        pytest.skip("Run pytest -m live -s to sign in, sync Drive, and call Gemini.")
    settings = get_settings()
    secrets = [settings.gemini_api_key, settings.google_oauth_client_secret, settings.api_key]
    if not settings.gemini_api_key.strip():
        pytest.skip("GEMINI_API_KEY is not set")
    if not settings.google_oauth_configured:
        pytest.fail("Set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET in .env")
    budget = int(os.environ.get("LIVE_TOKEN_BUDGET") or "200000")
    engine = make_engine(settings)
    factory = make_session_factory(engine)
    indexing = False
    finished = False
    try:
        async with factory() as session:
            await _ensure_company(session)
            connection = await _connected(session)
        if connection is None:
            await _sign_in(settings)
            deadline = time.monotonic() + WAIT_SECONDS
            while True:
                async with factory() as session:
                    connection = await _connected(session)
                if connection is not None:
                    break
                if time.monotonic() > deadline:
                    pytest.fail("No Google token was saved. Allow Drive in the browser, then run pytest -m live -s again.")
                await asyncio.sleep(2)
        print(f"\nGoogle account saved for {COMPANY}: {connection.account_email or '(no email)'}")
        indexing = True
        await _clear_index(factory)
        print("\nStarting a fresh catalog for gil_test.")
        gemini = RecordingGemini(GeminiClient(settings), secrets, budget)
        async with factory() as session:
            config = await session.get(CustomerConfig, COMPANY)
            folders = {}
            if config and config.drive_folders_json:
                folders = json.loads(config.drive_folders_json or "{}")
            _dump("Drive folders", folders, secrets)
            for source in GOOGLE_SOURCES:
                report = await sync_customer(session, settings, gemini, COMPANY, source)
                _dump(f"Sync {source}", report, secrets)
            registry = Registry()
            register_all(registry)
            agents = load_agents(registry)
            result = await run_agent(
                session=session,
                agent=agents["office-assistant"],
                settings=settings,
                registry=registry,
                gemini=gemini,
                agents=agents,
                customer_id=COMPANY,
                conversation_id=None,
                user_id=USER_ID,
                message="What files can you see in Drive? Name the ones you find.",
                task=None,
                context={},
                trigger="chat",
            )
            _dump(
                "Agent result",
                {
                    "status": result.status,
                    "reply": result.reply,
                    "steps": [{"name": step.name, "args": step.args, "result": step.result} for step in result.steps],
                    "tokens": gemini.used,
                },
                secrets,
            )
            catalog = list((await session.execute(select(SourceItem).where(SourceItem.customer_id == COMPANY))).scalars())
            maps = list((await session.execute(select(SourceMap).where(SourceMap.customer_id == COMPANY))).scalars())
            syncs = list((await session.execute(select(SourceSync).where(SourceSync.customer_id == COMPANY))).scalars())
            _dump(
                "gil_test catalog",
                {
                    "syncs": [
                        {"source": row.source, "status": row.status, "items": row.items, "processed": row.processed, "failed": row.failed, "error": row.error}
                        for row in syncs
                    ],
                    "files": [{"source": row.source, "name": row.name, "path": row.path, "doc_type": row.doc_type, "summary": row.summary} for row in catalog],
                    "maps": [{"source": row.source, "body": row.body} for row in maps],
                },
                secrets,
            )
            snapshot = await _rows(session)
        _dump("Database", snapshot, secrets)
        assert connection is not None
        assert result.reply
        assert gemini.used <= budget
        finished = True
    except (KeyboardInterrupt, asyncio.CancelledError):
        if indexing and not finished:
            await _clear_index(factory)
            print("\nStopped early. Removed the partial catalog and embeddings.")
        raise
    finally:
        await engine.dispose()
