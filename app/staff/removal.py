"""Remove a person from a company: their history stays, without their personal details."""

from __future__ import annotations

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AgentRun, CompanyKey, Conversation, GeminiCall, Message, StaffLoginToken, StaffSession, User, UserSource, new_id, utcnow,
)

REMOVED_NAME = "Removed user"
REMOVED_DOMAIN = "@removed.invalid"


def is_removed(user: User) -> bool:
    return (user.email or "").endswith(REMOVED_DOMAIN)


async def is_last_admin(session: AsyncSession, user: User) -> bool:
    if user.role != "admin" or not user.active:
        return False
    others = await session.scalar(
        select(func.count()).select_from(User).where(
            User.customer_id == user.customer_id, User.role == "admin", User.active.is_(True), User.id != user.id
        )
    )
    return not others


async def remove_user(session: AsyncSession, user: User) -> None:
    """Anonymise and deactivate, and revoke every way in. Commits once, so it happens completely or not at all."""
    name, email = user.name, (user.email or user.phone or "").strip().lower()
    await _scrub_history(session, user, name)

    tokens = [StaffLoginToken.user_id == user.id]
    if email:
        shared = await session.scalar(
            select(func.count()).select_from(User).where(func.lower(User.email) == email, User.id != user.id)
        )
        same_email = func.lower(StaffLoginToken.email) == email
        # A sign-in link for the address alone stays only while someone else uses that address.
        tokens.append(same_email & (StaffLoginToken.customer_id == user.customer_id))
        if not shared:
            tokens.append(same_email)
    await session.execute(delete(StaffLoginToken).where(or_(*tokens)))
    await session.execute(delete(CompanyKey).where(CompanyKey.user_id == user.id))
    await session.execute(delete(UserSource).where(UserSource.user_id == user.id))
    await session.execute(
        update(StaffSession).where(StaffSession.user_id == user.id, StaffSession.revoked_at.is_(None)).values(revoked_at=utcnow())
    )

    user.name = REMOVED_NAME
    user.email = f"removed-{new_id()}{REMOVED_DOMAIN}"
    user.phone = None
    user.active = False
    user.allowed_agents = []
    user.last_company_id = None
    await session.commit()


async def _scrub_history(session: AsyncSession, user: User, name: str) -> None:
    """The name copied into inbox replies and events, and into the logged prompts of their own chats."""
    in_company = select(Conversation.id).where(Conversation.customer_id == user.customer_id)
    found = await session.scalars(
        select(Message).where(Message.conversation_id.in_(in_company), Message.type.in_(("text", "event", "note")))
    )
    events = {f"{verb} by {name}.": f"{verb} by {REMOVED_NAME}." for verb in ("Claimed", "Released")}
    for message in found:
        content = message.content or {}
        if content.get("author_id") == user.id:
            message.content = {**content, "author_name": REMOVED_NAME}
        elif message.type == "event" and content.get("text") in events:
            message.content = {**content, "text": events[content["text"]]}
    own = select(Conversation.id).where(Conversation.customer_id == user.customer_id, Conversation.user_id == user.id)
    await session.execute(update(GeminiCall).where(GeminiCall.conversation_id.in_(own)).values(request_body=None))
    await session.execute(update(AgentRun).where(AgentRun.conversation_id.in_(own)).values(prompt_snapshot=None))
