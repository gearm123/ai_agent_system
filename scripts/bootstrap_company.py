"""Create the first company and its admin user on an empty database. Safe to run twice.

Environment:
  BOOTSTRAP_COMPANY_NAME   required
  BOOTSTRAP_ADMIN_EMAIL    required
  BOOTSTRAP_COMPANY_ID     optional, default "main"
  BOOTSTRAP_ADMIN_NAME     optional, default the part of the email before the @

Run it after `alembic upgrade head`:  python scripts/bootstrap_company.py
"""

from __future__ import annotations

import asyncio
import os

from sqlalchemy import select

from app.agents.loader import OPT_IN_AGENTS
from app.config import get_settings
from app.db.models import Agent, Customer, User
from app.db.repositories import save_customer, sync_agents
from app.db.session import make_engine, make_session_factory
from app.knowledge.access import DATA_SOURCES


async def main() -> None:
    name = os.environ.get("BOOTSTRAP_COMPANY_NAME", "").strip()
    email = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
    if not name or "@" not in email:
        raise SystemExit("Set BOOTSTRAP_COMPANY_NAME and BOOTSTRAP_ADMIN_EMAIL.")
    company_id = os.environ.get("BOOTSTRAP_COMPANY_ID", "main").strip() or "main"
    admin_name = os.environ.get("BOOTSTRAP_ADMIN_NAME", "").strip() or email.split("@", 1)[0]

    engine = make_engine(get_settings())
    factory = make_session_factory(engine)
    async with factory() as session:
        await sync_agents(session)
        if await session.get(Customer, company_id) is None:
            agents = [agent for agent in (await session.execute(select(Agent.name))).scalars() if agent not in OPT_IN_AGENTS]
            await save_customer(session, customer_id=company_id, name=name, agents=agents, sources=list(DATA_SOURCES))
            await session.commit()
            print(f"Created company {company_id}.")
        else:
            print(f"Company {company_id} already exists.")
        found = await session.execute(select(User).where(User.customer_id == company_id, User.email == email))
        if found.scalars().first() is None:
            session.add(
                User(
                    id=f"admin-{company_id}",
                    customer_id=company_id,
                    name=admin_name,
                    role="admin",
                    email=email,
                    active=True,
                    allowed_agents=[],
                )
            )
            await session.commit()
            print(f"Created admin {email}.")
        else:
            print(f"Admin {email} already exists.")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
