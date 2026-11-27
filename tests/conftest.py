"""Database and HTTP fixtures."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.db.models import Base
from app.db.session import make_engine, make_session_factory
from app.main import create_app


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


@pytest.fixture
async def session():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = make_session_factory(engine)
    async with factory() as db:
        yield db
    await engine.dispose()


@pytest.fixture
async def api(tmp_path):
    database = (tmp_path / "test.db").as_posix()
    settings = make_settings(database_url=f"sqlite+aiosqlite:///{database}")
    application = create_app(settings)
    engine = make_engine(settings)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    await engine.dispose()
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, application
