"""Catalog one company's data sources. Website and Drive text is also embedded unless semantic search is off.

Usage: CUSTOMER_ID=local python -m scripts.sync_knowledge
"""

from __future__ import annotations

import asyncio
import json
import os

from app.config import get_settings
from app.db.session import make_engine, make_session_factory
from app.knowledge.sync import sync_customer
from app.llm.gemini_client import GeminiClient


async def main() -> None:
    customer_id = os.environ.get("CUSTOMER_ID", "").strip()
    if not customer_id:
        raise SystemExit("Set CUSTOMER_ID to the company whose sources should be indexed.")
    settings = get_settings()
    engine = make_engine(settings)
    factory = make_session_factory(engine)
    try:
        async with factory() as session:
            report = await sync_customer(session, settings, GeminiClient(settings), customer_id)
        print(json.dumps(report, ensure_ascii=False))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
