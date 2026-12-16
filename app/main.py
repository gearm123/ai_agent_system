"""FastAPI application."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

import json
import secrets
from base64 import urlsafe_b64decode

from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import facebook_connect, line, mcp_servers, meta, meta_app, telegram, twilio, webhooks, whatsapp, whatsapp_signup
from app.api import assist, approvals, auth_staff, connect_link, connections, conversations, customers, debug, drafts, health, inbox, jobs, notes, notifications, onboarding, public_chat, runs, schedules, staff_app, uploads, widgets
from app.api import dating, legal, office_addin, slack, teams, voice
from app.api.agents import build_agent_router
from app.api.conversations import register_conversation_lists
from app.api.notes import register_note_routes
from app.agents.loader import load_agents
from app.staff.hebrew import localized, translate, wants_hebrew
from app.config import Settings, get_settings
from app.core.registry import Registry
from app.companies import seed_local_from_server
from app.deps import get_session
from app.staff.access import ensure_platform_admins
from app.db.repositories import sync_agents
from app.db.session import make_engine, make_session_factory, startup_lock
from app.llm.gemini_client import GeminiClient
from app.logging_config import setup_logging
from app.security.reencrypt import reencrypt_stored_secrets
from app.tools import register_all

logger = logging.getLogger(__name__)
UI_FILE = Path(__file__).resolve().parents[1] / "static" / "ui" / "index.html"
APP_DIR = Path(__file__).resolve().parents[1] / "static" / "app"
EXTENSION_PATHS = ("/assist", "/matches", "/drafts")
CSRF_EXEMPT = ("/auth/email", "/auth/code", "/auth/consume", "/auth/choose", "/auth/embed", "/public/")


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
        async with startup_lock(engine):
            await reencrypt_stored_secrets(app.state.session_factory, app.state.settings)
            async with app.state.session_factory() as session:
                await sync_agents(session)
                await seed_local_from_server(session, app.state.settings)
                await ensure_platform_admins(session, app.state.settings)
                from app.core.run_log import ensure_prices, purge_review_logs

                await ensure_prices(session)
                from app.staff.access import ensure_admin_approval_policies

                await ensure_admin_approval_policies(session)
                await session.commit()
                await purge_review_logs(session, app.state.settings)
        logger.info("Loaded %s agents", len(app.state.agents))
        yield
        await engine.dispose()

    app = FastAPI(title="Business agent framework", lifespan=lifespan)
    app.state.settings = settings
    app.state.registry = registry
    app.state.agents = agents

    @app.exception_handler(StarletteHTTPException)
    async def staff_language_error(request: Request, exc: StarletteHTTPException) -> Response:
        if wants_hebrew(request) and isinstance(exc.detail, str):
            exc = StarletteHTTPException(exc.status_code, translate(exc.detail), exc.headers)
        return await http_exception_handler(request, exc)

    @app.exception_handler(RequestValidationError)
    async def staff_language_invalid(request: Request, exc: RequestValidationError) -> Response:
        if wants_hebrew(request):
            exc = RequestValidationError([{**error, "msg": translate(error["msg"])} for error in exc.errors()])
        return await request_validation_exception_handler(request, exc)

    app.include_router(health.router)
    app.include_router(legal.router)
    app.include_router(debug.router)
    agent_router = build_agent_router(agents)
    register_conversation_lists(agent_router, list(agents))
    register_note_routes(agent_router, list(agents))
    app.include_router(agent_router, prefix="/agents")
    app.include_router(customers.router)
    app.include_router(schedules.router)
    app.include_router(uploads.router)
    app.include_router(facebook_connect.router)  # before /connections/{platform}/callback, which would match it
    app.include_router(connections.router)
    app.include_router(connect_link.router)
    app.include_router(conversations.router)
    app.include_router(inbox.router)
    app.include_router(notes.router)
    app.include_router(approvals.router)
    app.include_router(notifications.router)
    app.include_router(runs.router)
    app.include_router(jobs.router)
    app.include_router(widgets.router)
    app.include_router(public_chat.router)
    app.include_router(mcp_servers.router)
    app.include_router(webhooks.router)
    app.include_router(telegram.router)
    app.include_router(telegram.webhook_router)
    app.include_router(whatsapp.router)
    app.include_router(whatsapp_signup.router)
    app.include_router(whatsapp.webhook_router)
    app.include_router(twilio.router)
    app.include_router(twilio.webhook_router)
    app.include_router(voice.router)
    app.include_router(voice.webhook_router)
    app.include_router(line.router)
    app.include_router(line.webhook_router)
    app.include_router(meta.router)
    app.include_router(meta.webhook_router)
    app.include_router(meta_app.router)
    app.include_router(slack.router)
    app.include_router(slack.public_router)
    app.include_router(teams.router)
    app.include_router(teams.public_router)
    app.include_router(auth_staff.router)
    app.include_router(staff_app.router)
    app.include_router(dating.router)
    app.include_router(office_addin.router)
    app.include_router(onboarding.router)
    app.include_router(assist.staff_router)
    app.include_router(assist.router)
    app.include_router(assist.drafts_router)
    app.include_router(drafts.router)
    app.include_router(drafts.staff_router)
    app.include_router(drafts.match_router)
    app.include_router(drafts.skipped_router)
    app.include_router(drafts.staff_skipped_router)

    @app.middleware("http")
    async def add_public_cors(request: Request, call_next):
        if request.method == "OPTIONS" and request.url.path.startswith("/public"):
            origin = request.headers.get("origin") or "*"
            return Response(
                status_code=204,
                headers={
                    "Access-Control-Allow-Origin": origin,
                    "Access-Control-Allow-Headers": "Content-Type, X-Widget-Key, X-Session-Token",
                    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                    "Access-Control-Max-Age": "600",
                    "Vary": "Origin",
                },
            )
        if request.method == "OPTIONS" and _staff_origin_ok(request):
            return Response(status_code=204, headers=_staff_cors_headers(request))
        extension = _extension_origin(request)
        if extension and request.method == "OPTIONS":
            return Response(
                status_code=204,
                headers={
                    "Access-Control-Allow-Origin": extension,
                    "Access-Control-Allow-Headers": "Content-Type, X-API-Key",
                    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                    "Access-Control-Max-Age": "600",
                    "Vary": "Origin",
                },
            )
        if _csrf_rejected(request):
            response = JSONResponse({"detail": localized(request, "The security token is missing.")}, status_code=403)
            return _apply_staff_cors(request, response)
        response = await call_next(request)
        response = public_chat.public_cors(request, response)
        office_addin.frame_headers(request, response)
        if extension:  # no Allow-Credentials: an extension signs in with its key, never with a cookie
            response.headers["Access-Control-Allow-Origin"] = extension
            response.headers["Vary"] = "Origin"
        return _apply_staff_cors(request, response)

    @app.get("/ui", include_in_schema=False)
    async def ui() -> FileResponse:
        return FileResponse(UI_FILE)

    @app.get("/app", include_in_schema=False)
    @app.get("/app/{rest:path}", include_in_schema=False)
    async def staff_page(
        request: Request,
        rest: str = "",
        session: AsyncSession = Depends(get_session),
    ):
        if rest:
            candidate = (APP_DIR / rest).resolve()
            if candidate.is_file() and APP_DIR.resolve() in candidate.parents:
                return FileResponse(candidate)
        index = APP_DIR / "index.html"
        if not index.is_file():
            return HTMLResponse("<p>The staff app has not been built.</p>", status_code=503)
        headers = {"Cache-Control": "no-cache"}  # a rebuilt app is picked up on the next load
        if rest.startswith("embed"):
            headers["Content-Security-Policy"] = await _embed_policy(session, request)
        return FileResponse(index, headers=headers)

    @app.get("/dating", include_in_schema=False)
    @app.get("/dating/{rest:path}", include_in_schema=False)
    async def dating_page(rest: str = "") -> Response:
        """The staff app again; it sees the address and shows only the dating-coach views."""
        index = APP_DIR / "index.html"
        if not index.is_file():
            return HTMLResponse("<p>The staff app has not been built.</p>", status_code=503)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app


def _extension_origin(request: Request) -> str:
    """A browser extension's origin, on the dating-coach endpoints the runners use. Otherwise empty."""
    origin = request.headers.get("origin") or ""
    if not origin.startswith("chrome-extension://"):
        return ""
    path = request.url.path
    return origin if any(path == root or path.startswith(root + "/") for root in EXTENSION_PATHS) else ""


def _staff_origin_ok(request: Request) -> bool:
    origin = (request.headers.get("origin") or "").rstrip("/")
    if not origin:
        return False
    host = origin.split("://", 1)[-1]
    if host == request.url.netloc:
        return True
    settings = request.app.state.settings
    allowed = {item.strip().rstrip("/") for item in (settings.app_origins or "").split(",") if item.strip()}
    allowed.add((settings.public_base_url or "").rstrip("/"))
    return origin in allowed


def _staff_cors_headers(request: Request) -> dict:
    origin = (request.headers.get("origin") or "").rstrip("/")
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Credentials": "true",
        "Access-Control-Allow-Headers": "Content-Type, X-CSRF-Token, X-API-Key, X-Staff-Lang",
        "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
        "Access-Control-Max-Age": "600",
        "Vary": "Origin",
    }


def _apply_staff_cors(request: Request, response: Response) -> Response:
    if _staff_origin_ok(request):
        for key, value in _staff_cors_headers(request).items():
            response.headers[key] = value
    return response


def _csrf_rejected(request: Request) -> bool:
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return False
    if not request.cookies.get("staff_session") or request.headers.get("x-api-key"):
        return False
    if request.headers.get("x-staff-session") is not None:
        return False
    path = request.url.path
    if any(path.startswith(prefix) for prefix in CSRF_EXEMPT):
        return False
    cookie = request.cookies.get("staff_csrf") or ""
    header = request.headers.get("x-csrf-token") or ""
    if not cookie or not header or len(cookie) != len(header):
        return True
    return not secrets.compare_digest(cookie, header)


async def _embed_policy(session: AsyncSession, request: Request) -> str:
    from app.db.models import CustomerConfig
    from app.security.crypto import decrypt_text
    from app.staff.branding import company_for_host
    from app.staff.login import read_employee
    from app.widgets import frame_ancestors

    config = None
    token = request.query_params.get("token") or ""
    if "." in token:
        try:
            body = token.split(".", 1)[0]
            preview = json.loads(urlsafe_b64decode(body + "=" * (-len(body) % 4)))
            config = await session.get(CustomerConfig, str(preview.get("company_id") or ""))
            if config is None or not config.embed_secret_enc:
                config = None
            else:
                read_employee(decrypt_text(request.app.state.settings, config.embed_secret_enc), token)
        except Exception:
            config = None
    if config is None:
        found = await company_for_host(session, request.url.netloc)
        config = found[1] if found else None
    origins = list(config.embed_origins or []) if config is not None else []
    if not origins:
        return "frame-ancestors 'self'"
    return frame_ancestors(origins)


app = create_app()
