"""FastAPI application."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.api import approvals, connections, conversations, customers, health, inbox, jobs, notes, notifications, runs, schedules, uploads
from app.api.agents import build_agent_router
from app.api.conversations import register_conversation_lists
from app.api.notes import register_note_routes
from app.agents.loader import load_agents
from app.config import Settings, get_settings
from app.core.registry import Registry
from app.companies import seed_local_from_server
from app.db.repositories import sync_agents
from app.db.session import make_engine, make_session_factory
from app.llm.gemini_client import GeminiClient
from app.logging_config import setup_logging
from app.tools import register_all

logger = logging.getLogger(__name__)
UI_FILE = Path(__file__).resolve().parents[1] / "static" / "ui" / "index.html"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    registry = Registry()
    register_all(registry)
    agents = load_agents(registry)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging()
        engine = make_engine(app.state.settings)
        app.state.engine = engine
        app.state.session_factory = make_session_factory(engine)
        app.state.gemini = GeminiClient(app.state.settings)
        async with app.state.session_factory() as session:
            await sync_agents(session)
            await seed_local_from_server(session, app.state.settings)
        logger.info("Loaded %s agents", len(app.state.agents))
        yield
        await engine.dispose()

    app = FastAPI(title="Business agent framework", lifespan=lifespan)
    app.state.settings = settings
    app.state.registry = registry
    app.state.agents = agents

    app.include_router(health.router)
    agent_router = build_agent_router(agents)
    register_conversation_lists(agent_router, list(agents))
    register_note_routes(agent_router, list(agents))
    app.include_router(agent_router, prefix="/agents")
    app.include_router(customers.router)
    app.include_router(schedules.router)
    app.include_router(uploads.router)
    app.include_router(connections.router)
    app.include_router(conversations.router)
    app.include_router(inbox.router)
    app.include_router(notes.router)
    app.include_router(approvals.router)
    app.include_router(notifications.router)
    app.include_router(runs.router)
    app.include_router(jobs.router)

    @app.get("/ui", include_in_schema=False)
    async def ui() -> FileResponse:
        return FileResponse(UI_FILE)

    return app


app = create_app()
