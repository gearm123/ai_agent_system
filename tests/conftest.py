"""Database and HTTP fixtures."""

from __future__ import annotations

import os

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import Pool, StaticPool

from app.config import Settings
from app.db.models import Base, Customer
from app.db.repositories import sync_agents
from app.db.session import make_engine, make_session_factory
from app.main import create_app


@event.listens_for(Pool, "connect")
def _enforce_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
    """Postgres always enforces foreign keys, so every SQLite test engine must too."""
    if "sqlite" not in type(dbapi_connection).__name__.lower():
        return
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def make_settings(**overrides) -> Settings:
    values = {
        "database_url": "sqlite+aiosqlite:///:memory:",
        "api_key": "test-key",
        "knowledge_sync_minutes": 0,
        "company_api_mode": "mock",
        "gemini_api_key": "",
        "google_service_account_json": "",
        "drive_folders_json": "{}",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _external_database_url() -> str | None:
    return os.environ.get("TEST_DATABASE_URL") or None


async def _prepare_schema(engine, url: str) -> None:
    async with engine.begin() as connection:
        if url.startswith("postgresql"):
            await connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
        if url.startswith("postgresql"):
            # Only migration 005 adds this column, so create_all misses it. It is left
            # unsized here (the migration uses vector(768)) because tests embed short vectors.
            await connection.execute(text("ALTER TABLE knowledge_chunks ADD COLUMN embedding_vec vector"))


async def seed_parents(session, *customer_ids: str) -> None:
    """Create the agent rows, and any missing companies, that foreign keys point at."""
    await sync_agents(session)
    for customer_id in customer_ids:
        if await session.get(Customer, customer_id) is None:
            session.add(Customer(id=customer_id, name=customer_id))
    await session.commit()


@pytest.fixture
async def session(request):
    """An empty database. @pytest.mark.parents("plant") adds the agents and those companies."""
    marker = request.node.get_closest_marker("parents")
    external = _external_database_url()
    if external:
        engine = create_async_engine(external)
        await _prepare_schema(engine, external)
        factory = make_session_factory(engine)
        async with factory() as db:
            if marker:
                await seed_parents(db, *marker.args)
            yield db
        await engine.dispose()
        return
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = make_session_factory(engine)
    async with factory() as db:
        if marker:
            await seed_parents(db, *marker.args)
        yield db
    await engine.dispose()


@pytest.fixture
async def api(tmp_path):
    external = _external_database_url()
    if external:
        settings = make_settings(database_url=external)
    else:
        database = (tmp_path / "test.db").as_posix()
        settings = make_settings(database_url=f"sqlite+aiosqlite:///{database}")
    application = create_app(settings)
    engine = make_engine(settings)
    if external:
        await _prepare_schema(engine, external)
    else:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    await engine.dispose()
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, application
