"""Companies that use the system, and the agents each one is allowed to use."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Customer
from app.db.repositories import customer_agent_names, customer_source_names, list_customers, save_customer
from app.deps import get_session, require_api_key
from app.schemas import CustomerIn, CustomerOut

router = APIRouter(prefix="/customers", dependencies=[Depends(require_api_key)])


@router.get("", response_model=list[CustomerOut])
async def get_customers(session: AsyncSession = Depends(get_session)) -> list[CustomerOut]:
    rows = await list_customers(session)
    listed = []
    for row in rows:
        agents = await customer_agent_names(session, row.id)
        sources = await customer_source_names(session, row.id)
        listed.append(CustomerOut(id=row.id, name=row.name, agents=agents or [], sources=sources or []))
    return listed


@router.get("/{customer_id}", response_model=CustomerOut)
async def get_customer(customer_id: str, session: AsyncSession = Depends(get_session)) -> CustomerOut:
    agents = await customer_agent_names(session, customer_id)
    if agents is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    customer = await session.get(Customer, customer_id)
    sources = await customer_source_names(session, customer_id)
    return CustomerOut(id=customer.id, name=customer.name, agents=agents, sources=sources or [])


@router.put("/{customer_id}", response_model=CustomerOut)
async def put_customer(
    customer_id: str,
    body: CustomerIn,
    session: AsyncSession = Depends(get_session),
) -> CustomerOut:
    if not customer_id.strip():
        raise HTTPException(status_code=400, detail="A customer id is required.")
    try:
        customer = await save_customer(
            session,
            customer_id=customer_id.strip(),
            name=body.name,
            agents=body.agents,
            sources=body.sources,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    agents = await customer_agent_names(session, customer.id)
    sources = await customer_source_names(session, customer.id)
    return CustomerOut(id=customer.id, name=customer.name, agents=agents or [], sources=sources or [])
