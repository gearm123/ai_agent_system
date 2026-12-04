"""Public chat widgets: keys, signed identity, and contact sessions."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies.keys import hash_key
from app.config import Settings
from app.db.models import Contact, ContactSession, Conversation, EmailLoginCode, Widget, new_id, utcnow
from app.security.crypto import decrypt_text, encrypt_text

SESSION_DAYS = 30
CODE_MINUTES = 10
CODE_ATTEMPTS = 5
IDENTITY_MAX_MINUTES = 15


def new_public_key() -> str:
    return "wk_" + secrets.token_urlsafe(18)


def new_identity_secret() -> str:
    return secrets.token_urlsafe(32)


def new_session_token() -> str:
    return "cs_" + secrets.token_urlsafe(32)


def _b64(raw: bytes) -> str:
    return urlsafe_b64encode(raw).decode().rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return urlsafe_b64decode(value + padding)


def sign_identity(secret: str, *, customer_id: str, name: str, email: str, exp: int) -> str:
    """Build the token a company's server passes to the widget."""
    body = _b64(
        json.dumps(
            {"customer_id": customer_id, "name": name, "email": email, "exp": exp},
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
    )
    digest = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    return body + "." + _b64(digest)


def read_identity(secret: str, token: str) -> dict:
    """Verify a portal token. Raises ValueError when it is missing, forged, or expired."""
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
    if not isinstance(payload, dict):
        raise ValueError("This sign-in is not valid.")
    exp = payload.get("exp")
    if not isinstance(exp, int):
        raise ValueError("This sign-in is not valid.")
    now = int(datetime.now(timezone.utc).timestamp())
    if exp < now:
        raise ValueError("This sign-in has expired.")
    if exp > now + IDENTITY_MAX_MINUTES * 60:
        raise ValueError("This sign-in is not valid.")
    buyer = str(payload.get("customer_id") or "").strip()
    if not buyer:
        raise ValueError("This sign-in is not valid.")
    return {
        "buyer_id": buyer,
        "name": str(payload.get("name") or "").strip(),
        "email": str(payload.get("email") or "").strip().lower(),
    }


def normalize_origin(value: str) -> str:
    text = (value or "").strip().rstrip("/")
    return text


def origin_allowed(origin: str | None, request_host: str, allowed: list) -> bool:
    if not origin:
        return True
    parsed = origin.strip().rstrip("/")
    if parsed.lower() == "null":
        return False
    host = parsed.split("://", 1)[-1].split("/")[0]
    if host == request_host:
        return True
    permitted = {normalize_origin(item) for item in allowed or [] if str(item).strip()}
    return parsed in permitted


def frame_ancestors(allowed: list) -> str:
    origins = [normalize_origin(item) for item in allowed or [] if str(item).strip()]
    parts = ["'self'", *origins]
    return "frame-ancestors " + " ".join(parts)


async def open_session(session: AsyncSession, contact: Contact, widget: Widget) -> str:
    raw = new_session_token()
    session.add(
        ContactSession(
            id=new_id(),
            token_hash=hash_key(raw),
            contact_id=contact.id,
            widget_id=widget.id,
            expires_at=utcnow() + timedelta(days=SESSION_DAYS),
        )
    )
    await session.commit()
    return raw


async def guest_contact(session: AsyncSession, widget: Widget) -> Contact:
    contact = Contact(
        id=new_id(),
        company_id=widget.company_id,
        name="Guest",
        email=None,
        buyer_id=None,
        is_guest=True,
    )
    session.add(contact)
    await session.commit()
    await session.refresh(contact)
    return contact


async def verified_contact(
    session: AsyncSession,
    widget: Widget,
    *,
    buyer_id: str | None,
    email: str | None,
    name: str,
) -> Contact:
    """Find the signed-in person for this company, or create one."""
    contact = None
    if buyer_id:
        result = await session.execute(
            select(Contact).where(
                Contact.company_id == widget.company_id,
                Contact.buyer_id == buyer_id,
                Contact.is_guest.is_(False),
            )
        )
        contact = result.scalars().first()
    if contact is None and email:
        email_match = select(Contact).where(
            Contact.company_id == widget.company_id,
            Contact.email == email,
            Contact.is_guest.is_(False),
        )
        if buyer_id:
            email_match = email_match.where(Contact.buyer_id.is_(None))
        contact = (await session.execute(email_match)).scalars().first()
    if contact is None:
        contact = Contact(
            id=new_id(),
            company_id=widget.company_id,
            name=name or email or "Customer",
            email=email or None,
            buyer_id=buyer_id or None,
            is_guest=False,
        )
        session.add(contact)
    else:
        contact.is_guest = False
        if name:
            contact.name = name
        if email:
            contact.email = email
        if buyer_id:
            contact.buyer_id = buyer_id
        contact.updated_at = utcnow()
    await session.commit()
    await session.refresh(contact)
    return contact


async def adopt_guest_chats(
    session: AsyncSession,
    *,
    guest_session: ContactSession | None,
    signed_contact: Contact,
) -> None:
    """Move the chats from this guest session onto the signed-in contact."""
    if guest_session is None:
        return
    guest = await session.get(Contact, guest_session.contact_id)
    if guest is None or not guest.is_guest:
        guest_session.contact_id = signed_contact.id
        await session.commit()
        return
    await session.execute(
        update(Conversation)
        .where(Conversation.contact_session_id == guest_session.id)
        .values(contact_id=signed_contact.id)
    )
    guest_session.contact_id = signed_contact.id
    guest_session.expires_at = utcnow() + timedelta(days=SESSION_DAYS)
    await session.commit()


async def session_by_token(
    session: AsyncSession,
    widget: Widget,
    raw_token: str | None,
) -> ContactSession | None:
    if not raw_token:
        return None
    result = await session.execute(
        select(ContactSession).where(
            ContactSession.token_hash == hash_key(raw_token),
            ContactSession.widget_id == widget.id,
        )
    )
    row = result.scalars().first()
    if row is None:
        return None
    expires = row.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires < datetime.now(timezone.utc):
        return None
    return row


def seal_secret(settings: Settings, secret: str) -> str:
    return encrypt_text(settings, secret)


def open_secret(settings: Settings, stored: str) -> str:
    return decrypt_text(settings, stored)


def new_login_code() -> str:
    return f"{secrets.randbelow(1000000):06d}"


async def store_login_code(session: AsyncSession, widget: Widget, email: str, code: str) -> None:
    session.add(
        EmailLoginCode(
            id=new_id(),
            widget_id=widget.id,
            email=email,
            code_hash=hash_key(code),
            expires_at=utcnow() + timedelta(minutes=CODE_MINUTES),
            attempts=0,
        )
    )
    await session.commit()


async def take_login_code(session: AsyncSession, widget: Widget, email: str, code: str) -> bool:
    result = await session.execute(
        select(EmailLoginCode)
        .where(EmailLoginCode.widget_id == widget.id, EmailLoginCode.email == email)
        .order_by(EmailLoginCode.created_at.desc())
    )
    row = result.scalars().first()
    if row is None:
        return False
    expires = row.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires < datetime.now(timezone.utc) or row.attempts >= CODE_ATTEMPTS:
        return False
    if not hmac.compare_digest(row.code_hash, hash_key(code)):
        row.attempts += 1
        await session.commit()
        return False
    claimed = await session.execute(delete(EmailLoginCode).where(EmailLoginCode.id == row.id))
    # Earlier codes for this address go too, so using the newest does not bring an older one back.
    await session.execute(
        delete(EmailLoginCode).where(EmailLoginCode.widget_id == widget.id, EmailLoginCode.email == email)
    )
    await session.commit()
    return claimed.rowcount == 1
