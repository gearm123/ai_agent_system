"""Companies that use the system, and the agents each one is allowed to use."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies import load_company, save_company_config
from app.companies.keys import issue_key
from app.db.models import ApprovalPolicy, Customer, SourceSync, User
from app.db.repositories import customer_agent_names, customer_source_names, list_customers, save_customer
from app.deps import get_session, require_api_key
from app.knowledge.trigger import request_sync
from app.schemas import CustomerIn, CustomerOut
from pydantic import BaseModel, Field
from sqlalchemy import select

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


class KeyIn(BaseModel):
    user_id: str = Field(min_length=1)


class ConfigIn(BaseModel):
    description: str | None = None
    website_url: str | None = None
    company_api_mode: str | None = None
    company_api_base_url: str | None = None
    company_api_guide: str | None = None
    company_api_auth: str | None = None
    company_api_paths: list[str] | None = None
    drive_folders_json: str | None = None
    google_delegated_user: str | None = None
    imap_host: str | None = None
    imap_user: str | None = None
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_user: str | None = None
    smtp_from: str | None = None
    microsoft_tenant_id: str | None = None
    microsoft_client_id: str | None = None
    microsoft_user: str | None = None
    company_api_token: str | None = None
    google_service_account_json: str | None = None
    imap_password: str | None = None
    smtp_password: str | None = None
    microsoft_client_secret: str | None = None
    timezone: str | None = None


@router.post("/{customer_id}/keys")
async def create_key(
    customer_id: str,
    body: KeyIn,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if await session.get(Customer, customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    raw = await issue_key(session, customer_id, body.user_id)
    return {"key": raw, "customer_id": customer_id, "user_id": body.user_id.strip()}


@router.get("/{customer_id}/config")
async def get_config(customer_id: str, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    if await session.get(Customer, customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    company = await load_company(session, request.app.state.settings, customer_id)
    flags = company.secret_flags()
    return {
        "customer_id": customer_id,
        "name": company.name,
        "description": company.description,
        "website_url": company.website_url,
        "company_api_mode": company.company_api_mode,
        "company_api_base_url": company.company_api_base_url,
        "company_api_guide": company.company_api_guide,
        "company_api_auth": company.company_api_auth,
        "company_api_paths": company.company_api_paths,
        "drive_folders": company.drive_folders,
        "google_delegated_user": company.google_delegated_user,
        "imap_host": company.imap_host,
        "imap_user": company.imap_user,
        "smtp_host": company.smtp_host,
        "smtp_port": company.smtp_port,
        "smtp_user": company.smtp_user,
        "smtp_from": company.smtp_from,
        "microsoft_tenant_id": company.microsoft_tenant_id,
        "microsoft_client_id": company.microsoft_client_id,
        "microsoft_user": company.microsoft_user,
        "timezone": company.timezone,
        "secrets": flags,
    }


@router.put("/{customer_id}/config")
async def put_config(
    customer_id: str,
    body: ConfigIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if await session.get(Customer, customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    values = body.model_dump(
        exclude={
            "company_api_token",
            "google_service_account_json",
            "imap_password",
            "smtp_password",
            "microsoft_client_secret",
        }
    )
    secrets = {
        "company_api_token": body.company_api_token or "",
        "google_service_account_json": body.google_service_account_json or "",
        "imap_password": body.imap_password or "",
        "smtp_password": body.smtp_password or "",
        "microsoft_client_secret": body.microsoft_client_secret or "",
    }
    await save_company_config(session, request.app.state.settings, customer_id, values, secrets)
    return await get_config(customer_id, request, session)


@router.get("/{customer_id}/sync")
async def get_sync(customer_id: str, session: AsyncSession = Depends(get_session)) -> list[dict]:
    if await session.get(Customer, customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    result = await session.execute(select(SourceSync).where(SourceSync.customer_id == customer_id))
    return [
        {
            "source": row.source,
            "status": {"ok": "ready", "error": "failed"}.get(row.status, row.status),
            "items": row.items,
            "processed": row.processed,
            "failed": row.failed,
            "chunks": row.chunks,
            "removed": row.removed,
            "error": row.error,
            "started_at": row.started_at.isoformat() if row.started_at else None,
            "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        }
        for row in result.scalars().all()
    ]


class UserIn(BaseModel):
    name: str = Field(min_length=1)
    role: str = Field(min_length=1)


class PolicyIn(BaseModel):
    action: str = Field(min_length=1)
    approver_role: str = Field(min_length=1)
    conditions: dict = Field(default_factory=dict)


@router.put("/{customer_id}/users/{user_id}")
async def put_user(
    customer_id: str,
    user_id: str,
    body: UserIn,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if await session.get(Customer, customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    user = await session.get(User, user_id)
    if user is not None and user.customer_id not in {None, customer_id}:
        raise HTTPException(status_code=409, detail="That user id belongs to another company.")
    if user is None:
        user = User(id=user_id, customer_id=customer_id, name=body.name.strip(), role=body.role.strip(), allowed_agents=[])
        session.add(user)
    else:
        user.customer_id = customer_id
        user.name = body.name.strip()
        user.role = body.role.strip()
    await session.commit()
    return {"customer_id": customer_id, "user_id": user_id, "name": user.name, "role": user.role}


@router.post("/{customer_id}/approval-policies")
async def add_policy(
    customer_id: str,
    body: PolicyIn,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if await session.get(Customer, customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    row = ApprovalPolicy(
        customer_id=customer_id,
        action=body.action.strip(),
        approver_role=body.approver_role.strip(),
        conditions=body.conditions or {},
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return {"id": row.id, "action": row.action, "approver_role": row.approver_role, "conditions": row.conditions or {}}


@router.get("/{customer_id}/approval-policies")
async def list_policies(customer_id: str, session: AsyncSession = Depends(get_session)) -> list[dict]:
    if await session.get(Customer, customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    result = await session.execute(select(ApprovalPolicy).where(ApprovalPolicy.customer_id == customer_id))
    return [
        {"id": row.id, "action": row.action, "approver_role": row.approver_role, "conditions": row.conditions or {}}
        for row in result.scalars().all()
    ]


@router.post("/{customer_id}/sync")
async def run_sync(customer_id: str, session: AsyncSession = Depends(get_session)) -> dict:
    if await session.get(Customer, customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    jobs = await request_sync(session, customer_id)
    return {"status": "queued", "job_id": jobs[-1].id if jobs else None, "customer_id": customer_id}
