"""Staff sign-in. The browser receives an HttpOnly session cookie, not an access key."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.security.client_ip import client_ip
from app.companies import load_company, overlay
from app.companies.keys import hash_key
from app.db.models import Customer, CustomerConnection, StaffLoginToken, User, new_id, utcnow
from app.deps import get_session
from app.queue.jobs import enqueue_signin_email
from app.staff.hebrew import wants_hebrew
from app.staff.access import (
    PLATFORM_ROLE,
    accounts_for_login,
    company_choices,
    sections_for,
    starting_company,
    user_email,
)
from app.staff.branding import branding_payload, company_for_host
from app.staff.login import (
    CHOICE_MINUTES,
    INVITE_DAYS,
    MAGIC_MINUTES,
    ensure_embed_secret,
    find_user,
    issue_token,
    read_employee,
    take_token,
)
from app.staff.sessions import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    clear_session_cookies,
    new_csrf_token,
    open_staff_session,
    request_is_https,
    revoke_token,
    session_from_token,
    set_session_cookies,
)
from app.widgets.limits import RateLimiter

router = APIRouter()
logger = logging.getLogger(__name__)

LINK_ANSWER = {"status": "sent"}
UNREGISTERED_ANSWER = {"status": "unregistered"}
TOO_MANY = "Too many attempts, try again in a few minutes."
LINKS_PER_EMAIL = 3  # in 15 minutes
LINKS_PER_IP = 10  # in an hour
CODE_VALID_MINUTES = 10
CODE_TRIES_PER_EMAIL = 5  # in 10 minutes
CODE_TRIES_PER_IP = 30  # in an hour
BAD_SIGNIN_CODE = "This code is not valid or has expired. Ask for a new email."


class EmailIn(BaseModel):
    email: str = Field(min_length=3)
    next: str = ""  # "dating": the emailed link opens /dating


class CodeSignInIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    code: str = Field(min_length=6, max_length=12)


class TokenIn(BaseModel):
    token: str = Field(min_length=8)


class ChoiceIn(BaseModel):
    choice_token: str = Field(min_length=8)
    company_id: str = ""


class SwitchIn(BaseModel):
    company_id: str = Field(min_length=1)


class EmbedIn(BaseModel):
    token: str = Field(min_length=8)
    context: dict | None = None


def _limiter(request: Request) -> RateLimiter:
    limiter = getattr(request.app.state, "staff_limiter", None)
    if limiter is None:
        limiter = RateLimiter()
        request.app.state.staff_limiter = limiter
    return limiter


def _origin(request: Request) -> str:
    scheme = "https" if request_is_https(request) else request.url.scheme
    return f"{scheme}://{request.url.netloc}"


def _b64(raw: bytes) -> str:
    return urlsafe_b64encode(raw).decode().rstrip("=")


def _b64decode(value: str) -> bytes:
    return urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _sign_state(secret: str, payload: dict) -> str:
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    digest = hmac.new((secret or "dev-local-key").encode(), body.encode(), hashlib.sha256).digest()
    return body + "." + _b64(digest)


def _read_state(secret: str, token: str) -> dict:
    if "." not in (token or ""):
        raise ValueError("This sign-in is not valid.")
    body, signature = token.split(".", 1)
    expected = hmac.new((secret or "dev-local-key").encode(), body.encode(), hashlib.sha256).digest()
    given = _b64decode(signature)
    if not hmac.compare_digest(expected, given):
        raise ValueError("This sign-in is not valid.")
    payload = json.loads(_b64decode(body))
    if not isinstance(payload, dict):
        raise ValueError("This sign-in is not valid.")
    return payload


async def profile(session: AsyncSession, request: Request) -> dict:
    actor = request.state.actor
    user = await session.get(User, actor.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in again.")
    company = await session.get(Customer, actor.customer_id) if actor.customer_id else None
    config = None
    if company is not None:
        from app.db.models import CustomerConfig

        config = await session.get(CustomerConfig, company.id)
    branding = branding_payload(company, config, request.app.state.settings)
    companies = []
    if actor.platform_admin:
        result = await session.execute(select(Customer).order_by(Customer.name))
        companies = [{"id": row.id, "name": row.name} for row in result.scalars()]
    sections = await sections_for(session, user, actor.customer_id or None)
    from app.api.drafts import uses_drafts

    return {
        "dating_drafts": company is not None and "chat" in sections and await uses_drafts(session, user, company.id),
        "user": {
            "id": user.id,
            "name": user.name,
            "email": user_email(user),
            "role": user.role,
        },
        "company": None
        if company is None
        else {"id": company.id, "name": company.name, "logo": branding["logo"], "colors": branding["colors"]},
        "platform_admin": actor.platform_admin,
        "companies": companies,
        "sections": sections,
        "branding": branding,
    }


def _signed_in(request: Request, body: dict, raw: str) -> JSONResponse:
    response = JSONResponse({"status": "signed_in", **body})
    set_session_cookies(response, request, raw, new_csrf_token())
    return response


async def _open_for_user(session: AsyncSession, user: User, page_context: dict | None = None) -> tuple[str, str | None]:
    platform = user.role == PLATFORM_ROLE
    customer_id = await starting_company(session, user) if platform else user.customer_id
    raw = await open_staff_session(
        session,
        user_id=user.id,
        customer_id=customer_id,
        platform_admin=platform,
        page_context=page_context,
    )
    return raw, customer_id


async def begin_login(session: AsyncSession, request: Request, email: str):
    users = await accounts_for_login(session, email)
    if not users:
        raise HTTPException(status_code=400, detail="No active account uses that email.")
    if len(users) == 1:
        raw, customer_id = await _open_for_user(session, users[0])
        request.state.actor = _actor_for(users[0], customer_id)
        request.state.actor.platform_admin = users[0].role == PLATFORM_ROLE
        body = await profile(session, request)
        return _signed_in(request, body, raw)
    choice = await issue_token(session, purpose="choice", email=email.strip().lower(), minutes=CHOICE_MINUTES)
    return {"status": "choose", "choice_token": choice, "companies": await company_choices(session, users)}


def _actor_for(user: User, customer_id: str | None):
    from app.deps import Actor

    return Actor(
        customer_id=customer_id or "",
        user_id=user.id,
        platform_admin=user.role == PLATFORM_ROLE,
        via="session",
    )


@router.post("/auth/email")
async def email_link(body: EmailIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    email = body.email.strip().lower()
    if "@" not in email:
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    # The limits come first and count every email, so they also slow down guessing which emails have accounts.
    limiter = _limiter(request)
    if not limiter.allow("staff-link-ip:" + client_ip(request), LINKS_PER_IP, 3600):
        raise HTTPException(status_code=429, detail=TOO_MANY)
    if not limiter.allow("staff-link:" + email, LINKS_PER_EMAIL, 15 * 60):
        raise HTTPException(status_code=429, detail=TOO_MANY)
    users = await accounts_for_login(session, email)
    if not users:
        return UNREGISTERED_ANSWER
    company_id = next((user.customer_id for user in users if user.customer_id), None)
    bound = request.app.state.settings
    sender_id = None  # the company whose SMTP sends it, otherwise the platform's
    if company_id and overlay(bound, await load_company(session, bound, company_id)).smtp_configured:
        sender_id = company_id
    elif not bound.smtp_configured:
        logger.warning("A sign-in link was not sent: email is not configured.")
        return LINK_ANSWER
    # Issued only once it can be sent, because issuing retires the older links.
    raw = await issue_token(session, purpose="magic", email=email, minutes=MAGIC_MINUTES)
    url = _origin(request) + ("/dating" if body.next == "dating" else "/app") + "/sign-in?token=" + raw
    code = await _issue_code(session, email)
    if wants_hebrew(request):
        code_line = f"או הזינו את הקוד הזה בחלון ההתחברות של Word או Excel (בתוקף ל-{CODE_VALID_MINUTES} דקות): {code}"
    else:
        code_line = f"Or enter this code in the Word or Excel sign-in window (valid {CODE_VALID_MINUTES} minutes): {code}"
    await enqueue_signin_email(
        session,
        bound,
        to=email,
        subject="Your sign-in link",
        body=f"Sign in:\n{url}\n\nThis link expires in 15 minutes and works once.\n\n{code_line}",
        company_id=sender_id,
    )
    return LINK_ANSWER


def _code_key(email: str, code: str) -> str:
    return f"signin-code:{email}:{code}"


async def _issue_code(session: AsyncSession, email: str) -> str:
    """A 6-digit code beside the link. Only the newest one for an email works."""
    code = f"{secrets.randbelow(1_000_000):06d}"
    await session.execute(delete(StaffLoginToken).where(StaffLoginToken.purpose == "code", StaffLoginToken.email == email))
    session.add(StaffLoginToken(
        id=new_id(), token_hash=hash_key(_code_key(email, code)), purpose="code", email=email,
        expires_at=utcnow() + timedelta(minutes=CODE_VALID_MINUTES),
    ))
    await session.commit()
    return code


@router.post("/auth/code")
async def code_sign_in(body: CodeSignInIn, request: Request, session: AsyncSession = Depends(get_session)):
    email = body.email.strip().lower()
    limiter = _limiter(request)
    if not limiter.allow("staff-code-ip:" + client_ip(request), CODE_TRIES_PER_IP, 3600):
        raise HTTPException(status_code=429, detail=TOO_MANY)
    if not limiter.allow("staff-code:" + email, CODE_TRIES_PER_EMAIL, 10 * 60):
        raise HTTPException(status_code=429, detail=TOO_MANY)
    row = await take_token(session, _code_key(email, "".join(body.code.split())), "code")
    if row is None:
        raise HTTPException(status_code=401, detail=BAD_SIGNIN_CODE)
    return await begin_login(session, request, row.email)


@router.post("/auth/consume")
async def consume(body: TokenIn, request: Request, session: AsyncSession = Depends(get_session)):
    row = await take_token(session, body.token.strip(), "magic")
    if row is None:
        invite = await take_token(session, body.token.strip(), "invite")
        if invite is None:
            raise HTTPException(status_code=401, detail="This sign-in link is not valid.")
        user = await session.get(User, invite.user_id) if invite.user_id else None
        if user is None:
            raise HTTPException(status_code=401, detail="This sign-in link is not valid.")
        user.active = True
        if invite.role:
            user.role = invite.role
        if invite.name:
            user.name = invite.name
        user.email = invite.email
        await session.commit()
        raw, customer_id = await _open_for_user(session, user)
        request.state.actor = _actor_for(user, customer_id)
        return _signed_in(request, await profile(session, request), raw)
    return await begin_login(session, request, row.email)


@router.get("/auth/choice")
async def preview_choice(
    token: str = Query(min_length=8),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.companies.keys import hash_key
    from app.db.models import StaffLoginToken

    result = await session.execute(select(StaffLoginToken).where(StaffLoginToken.token_hash == hash_key(token)))
    row = result.scalars().first()
    if row is None or row.purpose != "choice" or row.used_at is not None:
        raise HTTPException(status_code=401, detail="Choose the company again.")
    users = await accounts_for_login(session, row.email)
    return {"companies": await company_choices(session, users)}


@router.post("/auth/choose")
async def choose(body: ChoiceIn, request: Request, session: AsyncSession = Depends(get_session)):
    row = await take_token(session, body.choice_token.strip(), "choice")
    if row is None:
        raise HTTPException(status_code=401, detail="Choose the company again.")
    users = await accounts_for_login(session, row.email)
    wanted = body.company_id.strip()
    picked = None
    for user in users:
        if wanted == "" and user.role == PLATFORM_ROLE:
            picked = user
        elif user.customer_id == wanted:
            picked = user
    if picked is None:
        raise HTTPException(status_code=404, detail="That company is not available for this email.")
    raw, customer_id = await _open_for_user(session, picked)
    request.state.actor = _actor_for(picked, customer_id)
    return _signed_in(request, await profile(session, request), raw)


@router.post("/auth/sign-out")
async def sign_out(request: Request, session: AsyncSession = Depends(get_session)) -> JSONResponse:
    await revoke_token(session, request.cookies.get(SESSION_COOKIE))
    response = JSONResponse({"status": "signed_out"})
    clear_session_cookies(response, request)
    return response


@router.get("/auth/options")
async def auth_options(
    request: Request,
    host: str = Query(default=""),
    session: AsyncSession = Depends(get_session),
) -> dict:
    settings = request.app.state.settings
    found = await company_for_host(session, host or request.url.netloc)
    google = settings.google_oauth_configured
    microsoft = settings.microsoft_oauth_configured
    if found is not None:
        company, _config = found
        result = await session.execute(
            select(CustomerConnection.platform).where(
                CustomerConnection.customer_id == company.id,
                CustomerConnection.status == "active",
            )
        )
        connected = set(result.scalars().all())
        google = google and "google" in connected
        microsoft = microsoft and "microsoft" in connected
    return {"google": google, "microsoft": microsoft}


@router.get("/public/branding")
async def public_branding(
    request: Request,
    host: str = Query(default=""),
    session: AsyncSession = Depends(get_session),
) -> dict:
    settings = request.app.state.settings
    found = await company_for_host(session, host or request.headers.get("host") or "")
    if found is None:
        payload = branding_payload(None, None, settings)
    else:
        payload = branding_payload(found[0], found[1], settings)
    options = await auth_options(request, host, session)
    payload.update(options)
    return payload


def _oauth_start(request: Request, provider: str, next_page: str = "") -> RedirectResponse:
    settings = request.app.state.settings
    if provider == "google" and not settings.google_oauth_configured:
        raise HTTPException(status_code=400, detail="Google sign-in is not configured.")
    if provider == "microsoft" and not settings.microsoft_oauth_configured:
        raise HTTPException(status_code=400, detail="Microsoft sign-in is not configured.")
    redirect_uri = _origin(request) + f"/auth/{provider}/callback"
    extra = {"next": next_page} if next_page in ("addin", "dating") else {}  # back to the Office add-in's dialog, or to /dating
    state = _sign_state(settings.api_key, {"provider": provider, "origin": _origin(request), **extra})
    if provider == "google":
        query = urlencode(
            {
                "client_id": settings.google_oauth_client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "prompt": "select_account",
            }
        )
        url = "https://accounts.google.com/o/oauth2/v2/auth?" + query
    else:
        query = urlencode(
            {
                "client_id": settings.microsoft_oauth_client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
            }
        )
        tenant = settings.microsoft_oauth_tenant or "common"
        url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize?" + query
    return RedirectResponse(url, status_code=302)


async def _oauth_email(settings, provider: str, code: str, redirect_uri: str) -> str:
    if provider == "google":
        token_url = "https://oauth2.googleapis.com/token"
        data = {
            "code": code,
            "client_id": settings.google_oauth_client_id,
            "client_secret": settings.google_oauth_client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
        userinfo = "https://openidconnect.googleapis.com/v1/userinfo"
    else:
        tenant = settings.microsoft_oauth_tenant or "common"
        token_url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
        data = {
            "code": code,
            "client_id": settings.microsoft_oauth_client_id,
            "client_secret": settings.microsoft_oauth_client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
        userinfo = "https://graph.microsoft.com/oidc/userinfo"
    async with httpx.AsyncClient(timeout=20) as client:
        token = await client.post(token_url, data=data)
        if token.status_code >= 400:
            raise HTTPException(status_code=400, detail="The sign-in provider rejected the request.")
        access = token.json().get("access_token") or ""
        profile_response = await client.get(userinfo, headers={"Authorization": f"Bearer {access}"})
    if profile_response.status_code >= 400:
        raise HTTPException(status_code=400, detail="The sign-in provider did not return an email.")
    email = str(profile_response.json().get("email") or profile_response.json().get("preferred_username") or "")
    email = email.strip().lower()
    if "@" not in email:
        raise HTTPException(status_code=400, detail="The sign-in provider did not return an email.")
    return email


@router.get("/auth/google/start")
async def google_start(request: Request, next: str = "") -> RedirectResponse:
    return _oauth_start(request, "google", next)


@router.get("/auth/microsoft/start")
async def microsoft_start(request: Request, next: str = "") -> RedirectResponse:
    return _oauth_start(request, "microsoft", next)


async def _oauth_callback(provider: str, request: Request, session: AsyncSession, code: str | None, state: str | None, error: str | None):
    origin = _origin(request)
    if error or not code or not state:
        return RedirectResponse(origin + "/app/sign-in?error=denied", status_code=302)
    try:
        payload = _read_state(request.app.state.settings.api_key, state)
    except Exception:
        return RedirectResponse(origin + "/app/sign-in?error=denied", status_code=302)
    if payload.get("provider") != provider:
        return RedirectResponse(origin + "/app/sign-in?error=denied", status_code=302)
    addin = payload.get("next") == "addin"
    home = "/dating" if payload.get("next") == "dating" else "/app"
    sign_in = origin + ("/addin/login" if addin else home + "/sign-in")
    email = await _oauth_email(request.app.state.settings, provider, code, origin + f"/auth/{provider}/callback")
    found = await company_for_host(session, request.url.netloc)
    if found is not None:
        result = await session.execute(
            select(CustomerConnection).where(
                CustomerConnection.customer_id == found[0].id,
                CustomerConnection.platform == provider,
            )
        )
        connection = result.scalars().first()
        if connection is None or connection.status != "active":
            return RedirectResponse(sign_in + "?error=not_connected", status_code=302)
    users = await accounts_for_login(session, email)
    if found is not None:
        users = [user for user in users if user.customer_id == found[0].id or user.role == PLATFORM_ROLE]
    if not users:
        return RedirectResponse(sign_in + "?error=unknown", status_code=302)
    if len(users) == 1:
        raw, _customer = await _open_for_user(session, users[0])
        response = RedirectResponse(sign_in + "?signed_in=1" if addin else origin + home + "/", status_code=302)
        set_session_cookies(response, request, raw, new_csrf_token())
        return response
    choice = await issue_token(session, purpose="choice", email=email, minutes=CHOICE_MINUTES)
    return RedirectResponse(sign_in + "?choice=" + choice, status_code=302)


@router.get("/auth/google/callback")
async def google_callback(
    request: Request,
    session: AsyncSession = Depends(get_session),
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    return await _oauth_callback("google", request, session, code, state, error)


@router.get("/auth/microsoft/callback")
async def microsoft_callback(
    request: Request,
    session: AsyncSession = Depends(get_session),
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    return await _oauth_callback("microsoft", request, session, code, state, error)


@router.post("/auth/embed")
async def embed_sign_in(body: EmbedIn, request: Request, session: AsyncSession = Depends(get_session)):
    from app.security.crypto import decrypt_text

    company_hint = ""
    try:
        padded = body.token.split(".", 1)[0]
        preview = json.loads(_b64decode(padded))
        company_hint = str(preview.get("company_id") or "")
    except Exception as exc:
        raise HTTPException(status_code=401, detail="This sign-in is not valid.") from exc
    found = await company_for_host(session, request.url.netloc)
    if found is not None and found[0].id != company_hint:
        raise HTTPException(status_code=401, detail="This sign-in is not valid.")
    config = None
    if company_hint:
        from app.db.models import CustomerConfig

        config = await session.get(CustomerConfig, company_hint)
    if config is None or not config.embed_secret_enc:
        raise HTTPException(status_code=401, detail="This sign-in is not valid.")
    try:
        claims = read_employee(decrypt_text(request.app.state.settings, config.embed_secret_enc), body.token)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    user = await find_user(
        session,
        customer_id=claims["company_id"],
        email=claims["email"],
        user_id=claims["user_id"],
    )
    if user is None or user.role == PLATFORM_ROLE:
        raise HTTPException(status_code=401, detail="This sign-in is not valid.")
    context = dict(body.context or {})
    context.pop("customer_id", None)
    context.pop("buyer_id", None)
    raw = await open_staff_session(
        session,
        user_id=user.id,
        customer_id=user.customer_id,
        platform_admin=False,
        page_context=context or None,
        embedded=True,
    )
    request.state.actor = _actor_for(user, user.customer_id)
    return _signed_in(request, {**await profile(session, request), "session_token": raw}, raw)
