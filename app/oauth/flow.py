"""Consent screens for Google and Microsoft. One login covers every source on that platform."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

from app.config import Settings

GOOGLE = "google"
MICROSOFT = "microsoft"
PLATFORMS = (GOOGLE, MICROSOFT)
STATE_MINUTES = 10

GOOGLE_SOURCES = {
    "drive": "https://www.googleapis.com/auth/drive",
    "gmail": (
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.send",
        "https://www.googleapis.com/auth/gmail.compose",
    ),
    "google_calendar": (
        "https://www.googleapis.com/auth/calendar.readonly",
        "https://www.googleapis.com/auth/calendar.events",
    ),
}
MICROSOFT_SOURCES = {
    "outlook_mail": ("Mail.ReadWrite", "Mail.Send"),
    "outlook_calendar": "Calendars.ReadWrite",
    "onedrive": ("Files.ReadWrite.All", "Sites.Read.All"),
}
# One consent covers everything Microsoft 365 will use, so a customer approves once. The file scopes
# are requested before any file tool exists.
MICROSOFT_SCOPES = (
    "offline_access",
    "User.Read",
    "Mail.ReadWrite",
    "Mail.Send",
    "Calendars.ReadWrite",
    "Files.ReadWrite.All",
    "Sites.Read.All",
)
PLATFORM_SOURCES = {GOOGLE: GOOGLE_SOURCES, MICROSOFT: MICROSOFT_SOURCES}


@dataclass
class GrantedLogin:
    refresh_token: str
    scopes: str
    account_email: str | None


def sources_for(platform: str, requested: list[str] | None) -> list[str]:
    allowed = PLATFORM_SOURCES.get(platform)
    if allowed is None:
        raise ValueError("Unknown platform.")
    chosen = list(dict.fromkeys(requested or []))
    if not chosen:
        raise ValueError("Choose at least one data source.")
    unknown = [source for source in chosen if source not in allowed]
    if unknown:
        raise ValueError("These sources do not use this login: " + ", ".join(unknown))
    return chosen


def consent_url(
    settings: Settings, platform: str, sources: list[str], state: str, granted_scopes: str = "", choose_account: bool = False
) -> str:
    scopes = _scope_list(platform, sources, granted_scopes)
    redirect_uri = callback_url(settings, platform)
    if platform == GOOGLE:
        if not settings.google_oauth_configured:
            raise ValueError("Google OAuth is not configured. Set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET.")
        query = urlencode(
            {
                "client_id": settings.google_oauth_client_id.strip(),
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": " ".join(scopes),
                "state": state,
                "access_type": "offline",
                "prompt": "select_account consent" if choose_account else "consent",
                "include_granted_scopes": "true",
            }
        )
        return "https://accounts.google.com/o/oauth2/v2/auth?" + query
    if not settings.microsoft_oauth_configured:
        raise ValueError(
            "Microsoft OAuth is not configured. Set MICROSOFT_OAUTH_CLIENT_ID and MICROSOFT_OAUTH_CLIENT_SECRET."
        )
    tenant = _tenant(settings.microsoft_oauth_tenant)
    query = urlencode(
        {
            "client_id": settings.microsoft_oauth_client_id.strip(),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "response_mode": "query",
            "scope": " ".join(scopes),
            "state": state,
            "prompt": "consent",
        }
    )
    return f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize?" + query


def sign_state(secret: str, *, customer_id: str, platform: str, sources: list[str], link: str = "", return_to: str = "") -> str:
    if not secret:
        raise ValueError("Set API_KEY before opening a consent screen.")
    payload = {
        "customer_id": customer_id,
        "platform": platform,
        "sources": sources,
        "exp": int(time.time()) + STATE_MINUTES * 60,
        **({"return_to": return_to} if return_to else {}),
        **({"link": link} if link else {}),  # a customer's connect link started this
    }
    body = _encode(payload)
    digest = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{digest}"


def read_state(secret: str, token: str, *, platform: str) -> dict:
    if not secret or "." not in token:
        raise ValueError("This connection link is invalid or expired.")
    body, digest = token.rsplit(".", 1)
    expected = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, digest):
        raise ValueError("This connection link is invalid or expired.")
    try:
        payload = json.loads(_decode(body))
    except (json.JSONDecodeError, ValueError) as exc:
        raise ValueError("This connection link is invalid or expired.") from exc
    if payload.get("platform") != platform or int(payload.get("exp") or 0) < time.time():
        raise ValueError("This connection link is invalid or expired.")
    return payload


def callback_url(settings: Settings, platform: str) -> str:
    base = (settings.public_base_url or "http://127.0.0.1:8000").rstrip("/")
    return f"{base}/connections/{platform}/callback"


async def exchange_code(settings: Settings, platform: str, code: str) -> GrantedLogin:
    redirect_uri = callback_url(settings, platform)
    async with httpx.AsyncClient(timeout=30) as client:
        if platform == GOOGLE:
            token = await _form(
                client,
                "https://oauth2.googleapis.com/token",
                {
                    "code": code,
                    "client_id": settings.google_oauth_client_id.strip(),
                    "client_secret": settings.google_oauth_client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            email = await _google_email(client, token.get("access_token") or "")
        else:
            tenant = _tenant(settings.microsoft_oauth_tenant)
            token = await _form(
                client,
                f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
                {
                    "code": code,
                    "client_id": settings.microsoft_oauth_client_id.strip(),
                    "client_secret": settings.microsoft_oauth_client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            email = await _microsoft_email(client, token.get("access_token") or "")
    return GrantedLogin(
        refresh_token=token.get("refresh_token") or "",
        scopes=token.get("scope") or "",
        account_email=email,
    )


def _scope_list(platform: str, sources: list[str], granted_scopes: str) -> list[str]:
    catalog = PLATFORM_SOURCES[platform]
    scopes: list[str] = []
    for source in sources:
        raw = catalog[source]
        scopes.extend([raw] if isinstance(raw, str) else list(raw))
    if platform == GOOGLE:
        scopes = ["openid", "email", *scopes]
    else:
        scopes = [*MICROSOFT_SCOPES, *(scope for scope in scopes if scope not in MICROSOFT_SCOPES)]
    for scope in granted_scopes.split():
        if scope not in scopes:
            scopes.append(scope)
    return scopes


def _tenant(value: str) -> str:
    tenant = (value or "common").strip()
    if tenant in {"common", "organizations", "consumers"}:
        return tenant
    if len(tenant) == 36 and all(character in "0123456789abcdef-" for character in tenant.lower()):
        return tenant
    return "common"


def _encode(payload: dict) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(body: str) -> str:
    padding = "=" * (-len(body) % 4)
    return base64.urlsafe_b64decode(body + padding).decode()


async def _form(client: httpx.AsyncClient, url: str, data: dict) -> dict:
    response = await client.post(url, data=data)
    if response.status_code >= 400:
        raise RuntimeError("The sign-in service rejected the authorization code.")
    return response.json()


async def _google_email(client: httpx.AsyncClient, access_token: str) -> str | None:
    if not access_token:
        return None
    response = await client.get(
        "https://www.googleapis.com/oauth2/v2/userinfo",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    if response.status_code >= 400:
        return None
    return response.json().get("email") or None


async def _microsoft_email(client: httpx.AsyncClient, access_token: str) -> str | None:
    if not access_token:
        return None
    response = await client.get(
        "https://graph.microsoft.com/v1.0/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    if response.status_code >= 400:
        return None
    body = response.json()
    return body.get("mail") or body.get("userPrincipalName") or None
