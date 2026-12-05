"""Standalone deployment: the migrations switch, the startup lock, the Gemini backend and socket database URLs."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core import backup
from app.db.session import make_engine, startup_lock
from app.llm import gemini_client
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parents[1]


def test_migrations_run_by_default(monkeypatch):
    monkeypatch.delenv("RUN_MIGRATIONS_ON_START", raising=False)
    assert make_settings().run_migrations_on_start
    assert make_settings(run_migrations_on_start="").run_migrations_on_start
    assert not make_settings(run_migrations_on_start="false").run_migrations_on_start


@pytest.mark.parametrize("flag,migrated", [(None, True), ("false", False)])
def test_alembic_follows_the_migrations_flag(tmp_path, flag, migrated):
    database = tmp_path / "flag.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{database.as_posix()}"}
    env.pop("RUN_MIGRATIONS_ON_START", None)
    if flag:
        env["RUN_MIGRATIONS_ON_START"] = flag
    done = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert (database.exists() and database.stat().st_size > 0) is migrated
    assert ("no migrations were run" in done.stderr) is not migrated


async def test_startup_lock_does_nothing_on_sqlite():
    engine = make_engine(make_settings())
    ran = []
    async with startup_lock(engine):
        ran.append(True)
    assert ran == [True]
    await engine.dispose()


async def test_startup_lock_takes_a_postgres_advisory_lock():
    events = []

    class Connection:
        async def execute(self, statement, params):
            events.append(str(statement))

    class Engine:
        dialect = SimpleNamespace(name="postgresql")

        @asynccontextmanager
        async def begin(self):
            yield Connection()
            events.append("released")

    async with startup_lock(Engine()):
        events.append("startup")
    assert events == ["SELECT pg_advisory_xact_lock(:key)", "startup", "released"]


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"), reason="needs Postgres")
async def test_startup_lock_runs_one_instance_at_a_time():
    settings = make_settings(database_url=os.environ["TEST_DATABASE_URL"])
    engines = [make_engine(settings), make_engine(settings)]
    running, most = 0, 0

    async def start(engine):
        nonlocal running, most
        async with startup_lock(engine):
            running += 1
            most = max(most, running)
            await asyncio.sleep(0.2)
            running -= 1

    await asyncio.gather(*(start(engine) for engine in engines))
    assert most == 1
    for engine in engines:
        await engine.dispose()


@pytest.fixture
def made(monkeypatch):
    calls = []
    monkeypatch.setattr(gemini_client.genai, "Client", lambda **kwargs: calls.append(kwargs) or object())
    return calls


def test_gemini_uses_the_api_key_by_default(made):
    settings = make_settings(gemini_api_key="key")
    gemini_client.GeminiClient(settings)
    assert settings.gemini_configured
    assert made[0]["api_key"] == "key" and made[0]["http_options"].api_version == "v1beta"
    assert "vertexai" not in made[0]


def test_gemini_on_vertex_uses_default_credentials(made):
    settings = make_settings(gemini_backend="Vertex", gcp_project="proj", gcp_location="europe-west4")
    gemini_client.GeminiClient(settings)
    assert settings.gemini_configured
    assert made == [{"vertexai": True, "project": "proj", "location": "europe-west4"}]


@pytest.mark.parametrize("values", [{}, {"gemini_backend": "vertex", "gemini_api_key": "key", "gcp_project": "proj"}])
def test_gemini_without_its_settings_is_not_configured(made, values):
    settings = make_settings(**values)
    assert not settings.gemini_configured
    assert gemini_client.GeminiClient(settings)._client is None and not made


def test_unknown_gemini_backend_is_refused():
    with pytest.raises(ValueError):
        make_settings(gemini_backend="other")


@pytest.mark.parametrize(
    "url,host,port",
    [
        ("postgresql://u:p%40ss@/bot?host=/cloudsql/proj:region:db", "/cloudsql/proj:region:db", None),
        ("postgres://u:p%40ss@db.example.com:5433/bot", "db.example.com", "5433"),
    ],
)
def test_backup_reads_socket_and_host_urls(monkeypatch, url, host, port):
    for name in ("PGHOST", "PGPORT"):
        monkeypatch.delenv(name, raising=False)
    seen = {}

    def run(command, env, **kwargs):
        seen.update(env)
        return SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(backup.subprocess, "run", run)
    backup.dump_database(make_settings(database_url=url), "out.dump")
    assert (seen["PGHOST"], seen.get("PGPORT")) == (host, port)
    assert (seen["PGUSER"], seen["PGPASSWORD"], seen["PGDATABASE"]) == ("u", "p@ss", "bot")
