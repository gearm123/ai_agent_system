"""Create or refresh the "Sunset Realty" sales demo company. Safe to run again.

Settings are put back to the demo values on every run; documents, agents and sources are only added.
No users, secrets or emails. Run it after `alembic upgrade head`:  python -m scripts.seed_demo_company
"""

from __future__ import annotations

import asyncio

from app.api.uploads import index_upload
from app.config import Settings, get_settings
from app.connectors.mock_realty import REALTY_DATASET
from app.db.models import Customer, CustomerAgent, CustomerConfig, UploadedItem, utcnow
from app.db.repositories import customer_agent_names, enable_customer_sources, save_customer, sync_agents
from app.db.session import make_engine, make_session_factory
from app.llm.gemini_client import GeminiClient
from app.staff.access import ensure_admin_approval_policy

COMPANY_ID = "sunset-realty-demo"
NAME = "Sunset Realty"
AGENTS = ("website-assistant", "admin-assistant", "office-assistant")
DESCRIPTION = (
    "Sunset Realty is a demo real-estate agency selling and renting homes in Sunset Bay, Riverton and Maple Hills."
)
# The English real-estate starter from web/src/pages/onboardingStarters.ts; a test keeps them equal.
EXTRA_INSTRUCTIONS = (
    "Tone: friendly, professional and concise.\n"
    "From a lead, collect: name, phone or email, buying or renting, area, budget, number of rooms and timing.\n"
    "Do not promise: availability, prices, discounts, returns or mortgage approval.\n"
    "Hand off to a person when the visitor wants a viewing, negotiates a price or asks a legal question."
)
GUIDE = """Sunset Realty records: listings, leads and agents. Every id is a number; find it with a list or search first.

- List or search: GET /listings, /leads or /agents. params: {"query": "text"} searches all fields; a field name filters exactly, such as {"status": "available", "city": "Riverton", "rooms": 3}.
- Read: GET /listings/{id}, /leads/{id}, /agents/{id}
- Create: POST /listings (needs address), /leads (needs name), /agents (needs name)
- Update: PATCH /listings/{id}, /leads/{id}, /agents/{id} with only the fields that change
- Delete: DELETE /listings/{id}, /leads/{id}, /agents/{id}

Listing fields: address, city, price, rooms, status (available, under_offer, sold, for_rent, rented). A rental's price is per month.
Lead fields: name, email, phone, interest, status (new, contacted, viewing_scheduled, negotiating, closed, lost), assigned_agent (an agent id).
Agent fields: name, email, phone, area."""
RESOURCES = ("/listings", "/leads", "/agents")
WRITE_PATHS = [
    rule
    for root in RESOURCES
    for rule in (
        {"method": "PATCH", "path": f"{root}/{{id}}", "read": f"{root}/{{id}}"},
        {"method": "POST", "path": root, "delete": f"{root}/{{id}}"},
    )
]
WRITE_POLICY = {
    "default": "auto",
    "approve_deletes": True,
    "approve_bulk_over": 10,
    "rules": [{"match": {"tool": "company_api_request", "method": "DELETE"}, "decision": "approve"}],
}
DOCUMENTS = {
    "price-list": (
        "Sunset Realty price list.txt",
        """Sunset Realty - fees and price list (demo)
Selling a home: commission of 2% of the sale price, paid at closing.
Renting out a home: one month's rent, paid by the owner when the lease is signed.
Property management: 8% of the monthly rent.
Professional photos and floor plan: 250, free with an exclusive listing.
Home valuation: free for sellers.
Listing prices are in the company system and can change.""",
    ),
    "faq": (
        "Sunset Realty FAQ.txt",
        """Sunset Realty - frequently asked questions (demo)
Which areas do you cover? Sunset Bay, Riverton and Maple Hills.
How do I book a viewing? Leave your name and phone or email and an agent will confirm a time.
What do I need to rent? An ID, proof of income and one reference. The deposit is up to two months' rent.
Do you help with mortgages? We can introduce an independent advisor. We do not promise approval.
Can I negotiate the price? Offers go to an agent, who takes them to the owner.""",
    ),
    "office-hours": (
        "Sunset Realty office hours.txt",
        """Sunset Realty - office hours (demo)
Monday to Thursday: 09:00-18:00.
Friday: 09:00-14:00.
Saturday: viewings by appointment only.
Sunday: closed.
Office: 1 Promenade Square, Sunset Bay.""",
    ),
}


async def seed(settings: Settings) -> None:
    engine = make_engine(settings)
    factory = make_session_factory(engine)
    gemini = GeminiClient(settings)
    try:
        async with factory() as session:
            await sync_agents(session)
            if await session.get(Customer, COMPANY_ID) is None:
                await save_customer(session, customer_id=COMPANY_ID, name=NAME, agents=[], sources=[])
            enabled = await customer_agent_names(session, COMPANY_ID) or []
            session.add_all(CustomerAgent(customer_id=COMPANY_ID, agent_name=name) for name in AGENTS if name not in enabled)
            config = await session.get(CustomerConfig, COMPANY_ID)
            if config is None:
                config = CustomerConfig(customer_id=COMPANY_ID)
                session.add(config)
            config.description = DESCRIPTION
            config.extra_instructions = EXTRA_INSTRUCTIONS
            config.onboarding = {**(config.onboarding or {}), "business_type": "real_estate"}
            config.company_api_mode = "mock"
            config.company_api_dataset = REALTY_DATASET
            config.company_api_guide = GUIDE
            config.company_api_paths = list(RESOURCES)
            config.company_api_write_paths = WRITE_PATHS
            config.write_policy = WRITE_POLICY
            config.embed_agent = "admin-assistant"
            await ensure_admin_approval_policy(session, COMPANY_ID)
            await session.commit()
            await enable_customer_sources(session, COMPANY_ID, ["uploads"])
            for key, (name, text) in DOCUMENTS.items():
                item_id = f"sunset-demo-{key}"
                if await session.get(UploadedItem, item_id) is not None:
                    continue
                item = UploadedItem(
                    id=item_id, customer_id=COMPANY_ID, name=name, item_type="txt", text=text, created_at=utcnow()
                )
                session.add(item)
                await session.commit()
                indexed = await index_upload(gemini, session, item)
                print(f"Uploaded {name}" + ("" if indexed else " (not indexed for meaning search)") + ".")
        print(f"Demo company {COMPANY_ID} is ready.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed(get_settings()))
