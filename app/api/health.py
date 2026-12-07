"""Health checks. No API key."""

import logging
from datetime import timezone

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Job, utcnow
from app.deps import get_session

router = APIRouter()
logger = logging.getLogger(__name__)
WORKER_STALE_SECONDS = 180


@router.api_route("/health", methods=["GET", "HEAD"])
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.api_route("/health/worker", methods=["GET", "HEAD"])
async def worker_health(session: AsyncSession = Depends(get_session)) -> JSONResponse:
    """200 while the worker's last heartbeat is recent, else 503. One row is read."""
    try:
        row = await session.get(Job, "worker-heartbeat")
    except Exception:
        logger.warning("Worker health check could not read the database", exc_info=True)
        return JSONResponse({"status": "database unavailable"}, 503)
    if row is None or row.finished_at is None:
        return JSONResponse({"status": "stale", "seconds_ago": None, "detail": "The worker has never reported."}, 503)
    seen = row.finished_at if row.finished_at.tzinfo else row.finished_at.replace(tzinfo=timezone.utc)
    ago = max(0, int((utcnow() - seen).total_seconds()))
    fresh = ago < WORKER_STALE_SECONDS
    return JSONResponse({"status": "ok" if fresh else "stale", "seconds_ago": ago}, 200 if fresh else 503)
