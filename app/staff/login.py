"""Magic links, invites, company choice, and the signed employee token."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies.keys import hash_key
from app.db.models import CustomerConfig, StaffLoginToken, User, new_id, utcnow

MAGIC_MINUTES = 15
INVITE_DAYS = 7
CHOICE_MINUTES = 15


def _b64(raw: bytes) -> str:
    return urlsafe_b64encode(raw).decode().rstrip("=")


def _b64decode(value: str) -> bytes:
    return urlsafe_b64decode(value + "=" * (-len(value) % 4))


def new_login_token() -> str:
    return "sl_" + secrets.token_urlsafe(32)


def invite_token(secret: str, row_id: str) -> str:
    """An invite link can be shown again: it is made from the stored row and the server's secret, not stored."""
    digest = hmac.new(secret.encode(), f"invite:{row_id}".encode(), hashlib.sha256).digest()
    return "sl_" + urlsafe_b64encode(digest).decode().rstrip("=")


async def issue_token(
    session: AsyncSession,
    *,
    purpose: str,
    email: str,
    minutes: int,
    customer_id: str | None = None,
    user_id: str | None = None,
    role: str | None = None,
    name: str | None = None,
    secret: str = "",
) -> str:
    if purpose == "magic":
        # Only the newest sign-in link works: asking for another retires the unused ones.
        await session.execute(
            update(StaffLoginToken)
            .where(
                StaffLoginToken.purpose == "magic",
                StaffLoginToken.email == email.strip().lower(),
                StaffLoginToken.used_at.is_(None),
            )
            .values(used_at=utcnow())
        )
    row_id = new_id()
    raw = invite_token(secret, row_id) if secret and purpose == "invite" else new_login_token()
    session.add(
        StaffLoginToken(
            id=row_id,
            token_hash=hash_key(raw),
            purpose=purpose,
            email=email.strip().lower(),
            customer_id=customer_id,
            user_id=user_id,
            role=role,
            name=name,
            expires_at=utcnow() + timedelta(minutes=minutes),
        )
    )
    await session.commit()
    return raw


async def take_token(session: AsyncSession, raw: str, purpose: str) -> StaffLoginToken | None:
    if not raw:
        return None
    result = await session.execute(select(StaffLoginToken).where(StaffLoginToken.token_hash == hash_key(raw)))
    row = result.scalars().first()
    if row is None or row.purpose != purpose or row.used_at is not None:
        return None
    expires = row.expires_at
    if expires.tzinfo is None:
        from datetime import timezone

        expires = expires.replace(tzinfo=timezone.utc)
    if expires < utcnow():
        return None
    # Conditional, so two requests arriving together cannot both use it.
    claimed = await session.execute(
        update(StaffLoginToken)
        .where(StaffLoginToken.id == row.id, StaffLoginToken.used_at.is_(None))
        .values(used_at=utcnow())
    )
    await session.commit()
    return row if claimed.rowcount == 1 else None


def sign_employee(secret: str, *, company_id: str, email: str, user_id: str, exp: int) -> str:
    body = _b64(
        json.dumps(
            {"company_id": company_id, "email": email, "exp": exp, "user_id": user_id},
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
    )
    digest = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    return body + "." + _b64(digest)


def read_employee(secret: str, token: str) -> dict:
    if not secret or "." not in (token or ""):
        raise ValueError("This sign-in is not valid.")
    body, signature = token.split(".", 1)
    expected = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    try:
        given = _b64decode(signature)
    except Exception as exc:
        raise ValueError("This sign-in is not valid.") from exc
    if not hmac.compare_digest(expected, given):
        raise ValueError("This sign-in is not valid.")
    try:
        payload = json.loads(_b64decode(body))
    except Exception as exc:
        raise ValueError("This sign-in is not valid.") from exc
    exp = payload.get("exp") if isinstance(payload, dict) else None
    if not isinstance(exp, int):
        raise ValueError("This sign-in is not valid.")
    now = int(utcnow().timestamp())
    if exp < now or exp > now + MAGIC_MINUTES * 60:
        raise ValueError("This sign-in has expired." if exp < now else "This sign-in is not valid.")
    company_id = str(payload.get("company_id") or "").strip()
    email = str(payload.get("email") or "").strip().lower()
    user_id = str(payload.get("user_id") or "").strip()
    if not company_id or not (email or user_id):
        raise ValueError("This sign-in is not valid.")
    return {"company_id": company_id, "email": email, "user_id": user_id}


async def ensure_embed_secret(session: AsyncSession, settings, customer_id: str) -> str:
    from app.security.crypto import decrypt_text, encrypt_text

    row = await session.get(CustomerConfig, customer_id)
    if row is None:
        row = CustomerConfig(customer_id=customer_id)
        session.add(row)
        await session.commit()
        await session.refresh(row)
    if row.embed_secret_enc:
        return decrypt_text(settings, row.embed_secret_enc)
    secret = secrets.token_urlsafe(32)
    row.embed_secret_enc = encrypt_text(settings, secret)
    await session.commit()
    return secret


async def find_user(session: AsyncSession, *, customer_id: str, email: str, user_id: str) -> User | None:
    if user_id:
        user = await session.get(User, user_id)
        if user is not None and user.customer_id == customer_id and user.active:
            return user
    if email:
        from app.staff.access import accounts_for_login

        for user in await accounts_for_login(session, email):
            if user.customer_id == customer_id:
                return user
    return None
