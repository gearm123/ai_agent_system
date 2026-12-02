"""Embed already-synced website and Drive items that have no chunks.

Usage: python -m scripts.backfill_embeddings            (every company)
       CUSTOMER_ID=local python -m scripts.backfill_embeddings
"""

from __future__ import annotations

import asyncio
import json
import os

from sqlalchemy import select

from app.config import get_settings
from app.db.models import Customer
from app.db.session import make_engine, make_session_factory
from app.knowledge.sync import backfill_embeddings
from app.llm.gemini_client import GeminiClient


async def main() -> None:
    customer_id = os.environ.get("CUSTOMER_ID", "").strip()
    settings = get_settings()
    engine = make_engine(settings)
    factory = make_session_factory(engine)
    try:
        async with factory() as session:
            ids = [customer_id] if customer_id else list((await session.execute(select(Customer.id))).scalars().all())
            for company in ids:
                report = await backfill_embeddings(session, settings, GeminiClient(settings), company)
                print(json.dumps(report, ensure_ascii=False), flush=True)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
