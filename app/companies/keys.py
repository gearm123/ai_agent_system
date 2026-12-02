"""Company access keys. The raw key is returned once and only its hash is stored."""

from __future__ import annotations

import hashlib
import secrets

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CompanyKey, new_id, utcnow


def hash_key(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def find_key(session: AsyncSession, raw_key: str) -> CompanyKey | None:
    digest = hash_key(raw_key)
    result = await session.execute(select(CompanyKey).where(CompanyKey.key_hash == digest))
    return result.scalar_one_or_none()


async def issue_key(session: AsyncSession, customer_id: str, user_id: str, *, personal: bool = False) -> str:
    raw = "ck_" + secrets.token_urlsafe(32)
    session.add(
        CompanyKey(
            id=new_id(),
            customer_id=customer_id,
            user_id=user_id.strip(),
            key_hash=hash_key(raw),
            prefix=raw[:8],
            personal=personal,
            created_at=utcnow(),
        )
    )
    await session.commit()
    return raw
