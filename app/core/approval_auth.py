"""Decide whether this user may approve or reject a pending action."""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.api_connections import is_api_tool
from app.db.models import Approval, ApprovalPolicy, User
from app.deps import Actor

SENSITIVE_ACTIONS = frozenset(
    {
        "email_send",
        "send_sms",
        "word_create_document",
        "word_fill_placeholders",
        "word_replace_text",
        "word_append_paragraph",
        "gmail_reply_email",
        "gmail_create_draft",
        "google_calendar_create_event",
        "google_calendar_update_event",
        "google_calendar_cancel_event",
        "outlook_send_email",
        "outlook_reply_email",
        "outlook_create_draft",
        "outlook_create_event",
        "outlook_update_event",
        "outlook_cancel_event",
        "drive_upload_file",
        "drive_move_file",
        "drive_create_draft_document",
        "company_api_request",
    }
)


async def authorize_approval(session: AsyncSession, actor: Actor, approval: Approval) -> None:
    """The approver's role must match a policy. Sensitive actions cannot be self-approved."""
    user = await _role_user(session, actor, approval.customer_id)
    if user.role in {"platform_admin", "admin"}:
        return
    policies = await _policies(session, approval)
    matched = [row for row in policies if _conditions_match(row, approval)]
    if not any(row.approver_role == user.role for row in matched):
        raise HTTPException(status_code=403, detail="Your role cannot approve this action.")
    requester = str((approval.payload or {}).get("_user_id") or "")
    sensitive = approval.action in SENSITIVE_ACTIONS or is_api_tool(approval.action) or any(_marked_sensitive(row) for row in matched)
    if sensitive and requester and requester == actor.user_id:
        raise HTTPException(status_code=403, detail="You cannot approve your own request.")


async def may_decide(session: AsyncSession, actor: Actor, approval: Approval) -> bool:
    """Whether to offer this user Approve and Reject: the item is pending and they may approve it."""
    if approval.status != "pending":
        return False
    try:
        await authorize_approval(session, actor, approval)
    except HTTPException:
        return False
    return True


async def authorize_reject(session: AsyncSession, actor: Actor, approval: Approval) -> None:
    """The requester may withdraw their own request. Anyone else needs the approver role."""
    requester = str((approval.payload or {}).get("_user_id") or "")
    if requester and requester == actor.user_id:
        return
    await authorize_approval(session, actor, approval)


async def _role_user(session: AsyncSession, actor: Actor, customer_id: str) -> User:
    user = await session.get(User, actor.user_id)
    if user is None or not (user.role or "").strip():
        raise HTTPException(status_code=403, detail="This user has no role at this company.")
    if actor.platform_admin and user.role == "platform_admin":
        return user
    if user.customer_id != customer_id:
        raise HTTPException(status_code=403, detail="This user has no role at this company.")
    return user


async def _policies(session: AsyncSession, approval: Approval) -> list[ApprovalPolicy]:
    result = await session.execute(
        select(ApprovalPolicy).where(
            ApprovalPolicy.customer_id == approval.customer_id,
            ApprovalPolicy.action.in_([approval.action, "*"]),
        )
    )
    rows = list(result.scalars().all())
    exact = [row for row in rows if row.action == approval.action]
    return exact or [row for row in rows if row.action == "*"]


def _conditions_match(policy: ApprovalPolicy, approval: Approval) -> bool:
    args = (approval.payload or {}).get("args") or {}
    for key, expected in (policy.conditions or {}).items():
        if key == "sensitive":
            continue
        if args.get(key) != expected:
            return False
    return True


def _marked_sensitive(policy: ApprovalPolicy) -> bool:
    return bool((policy.conditions or {}).get("sensitive"))
