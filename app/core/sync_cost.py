"""The Gemini cost of source syncing and indexing.

Kept apart from agent runs' gemini_calls, so it never counts toward a company's usage limit.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import datetime
from typing import Iterator

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.run_log import call_cost, logged_tokens, price_for
from app.db.models import SyncCost
from app.llm.gemini_client import usage_sink

logger = logging.getLogger(__name__)


@contextmanager
def metered() -> Iterator[None]:
    """Note every Gemini call made inside. save() writes what was noted."""
    token = usage_sink.set([])
    try:
        yield
    finally:
        usage_sink.reset(token)


async def save(session: AsyncSession, customer_id: str, source: str, kind: str = "sync") -> None:
    """One cost row per noted call. A failure here is logged and never stops the sync."""
    sink = usage_sink.get()
    if not sink:
        return
    calls = list(sink)
    sink.clear()
    try:
        for model, at, response in calls:
            tokens = logged_tokens(response)
            price = await price_for(session, model, at)
            session.add(SyncCost(
                customer_id=customer_id, kind=kind, source=source, model=model, started_at=at,
                input_tokens=tokens["input"], output_tokens=tokens["output"], thinking_tokens=tokens["thinking"],
                cached_tokens=tokens["cached"], cost=call_cost(tokens, price),
            ))
        await session.commit()
    except Exception:
        logger.warning("Could not record the sync cost for %s %s", customer_id, source, exc_info=True)
        await session.rollback()


async def month_cost_usd(session: AsyncSession, customer_id: str, start: datetime, end: datetime) -> float:
    total = await session.scalar(
        select(func.coalesce(func.sum(SyncCost.cost), 0.0))
        .where(SyncCost.customer_id == customer_id, SyncCost.started_at >= start, SyncCost.started_at < end)
    )
    return float(total or 0)
