"""Which sections a role may open. The server checks this again on every request."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import ApprovalPolicy, Customer, User, new_id

PLATFORM_ROLE = "platform_admin"
COMPANY_ROLES = ("staff", "support", "manager", "admin")
INBOX_ROLES = {"support", "manager", "admin"}
REPORT_ROLES = {"manager", "admin"}


def user_email(user: User) -> str:
    if user.email:
        return user.email.strip().lower()
    phone = (user.phone or "").strip().lower()
    return phone if "@" in phone else ""


async def users_for_email(session: AsyncSession, email: str) -> list[User]:
    folded = email.strip().lower()
    result = await session.execute(select(User))
    matched = []
    for user in result.scalars():
        if user_email(user) == folded:
            matched.append(user)
    return matched


async def accounts_for_login(session: AsyncSession, email: str) -> list[User]:
    folded = email.strip().lower()
    return [user for user in await users_for_email(session, folded) if user.active and user_email(user) == folded]


async def can_approve(session: AsyncSession, customer_id: str, role: str) -> bool:
    if role == PLATFORM_ROLE:
        return True
    result = await session.execute(select(ApprovalPolicy.approver_role).where(ApprovalPolicy.customer_id == customer_id))
    return role in set(result.scalars().all())


async def sections_for(session: AsyncSession, user: User, customer_id: str | None) -> list[str]:
    if user.role == PLATFORM_ROLE:
        return ["chat", "approvals", "inbox", "reports", "admin"]
    if not customer_id:
        return []
    found = ["chat"]
    if await can_approve(session, customer_id, user.role):
        found.append("approvals")
    if user.role in INBOX_ROLES:
        found.append("inbox")
    if user.role in REPORT_ROLES:
        found.append("reports")
    if user.role == "admin":
        found.append("admin")
    return found


def require_section(allowed: list[str], section: str) -> None:
    from fastapi import HTTPException

    if section not in allowed:
        raise HTTPException(status_code=403, detail="This section is not available for your role.")


async def ensure_platform_admins(session: AsyncSession, settings: Settings) -> None:
    emails = [item.strip().lower() for item in (settings.platform_admin_emails or "").split(",") if item.strip()]
    for email in emails:
        existing = [
            user
            for user in await users_for_email(session, email)
            if user.role == PLATFORM_ROLE
        ]
        if existing:
            existing[0].active = True
            existing[0].email = email
            continue
        session.add(
            User(
                id="platform-" + new_id()[:8],
                customer_id=None,
                name=email.split("@", 1)[0],
                role=PLATFORM_ROLE,
                email=email,
                active=True,
                allowed_agents=[],
            )
        )
    if emails:
        await session.commit()


async def company_choices(session: AsyncSession, users: list[User]) -> list[dict]:
    choices = []
    for user in users:
        if user.role == PLATFORM_ROLE:
            choices.append({"company_id": "", "name": "Platform", "user_id": user.id, "role": user.role})
            continue
        company = await session.get(Customer, user.customer_id) if user.customer_id else None
        if company is None:
            continue
        choices.append(
            {"company_id": company.id, "name": company.name, "user_id": user.id, "role": user.role}
        )
    return choices
