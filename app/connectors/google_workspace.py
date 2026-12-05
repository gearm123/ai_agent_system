"""Google credentials that act as one Workspace user. Drive does not use this."""

from __future__ import annotations

import json

from app.config import Settings


class GoogleNotConfigured(RuntimeError):
    pass


def user_service(settings: Settings, refresh_token: str, scopes: list[str], api: str, version: str):
    if not settings.google_oauth_configured:
        raise GoogleNotConfigured(
            "Google OAuth is not configured. Set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET."
        )
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    from app.companies import note_reconnect, note_rotated_refresh

    credentials = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=settings.google_oauth_client_id.strip(),
        client_secret=settings.google_oauth_client_secret,
        scopes=scopes,
    )
    request = Request()
    try:
        credentials.refresh(request)
    except Exception as exc:
        if "invalid_grant" in str(exc).lower():
            note_reconnect("google")
            raise GoogleNotConfigured("Google needs to be reconnected.") from exc
        raise
    finally:
        request.session.close()
    rotated = credentials.refresh_token or ""
    if rotated and rotated != refresh_token:
        note_rotated_refresh("google", rotated)
    return build(api, version, credentials=credentials, cache_discovery=False)


def delegated_service(settings: Settings, scopes: list[str], api: str, version: str):
    from app.companies import company_service_account

    raw, delegated_user = company_service_account()
    if not raw.strip() or not delegated_user.strip():
        raise GoogleNotConfigured("Google is not configured for this company.")
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    info = json.loads(raw)
    credentials = service_account.Credentials.from_service_account_info(info, scopes=scopes)
    delegated = credentials.with_subject(delegated_user.strip())
    return build(api, version, credentials=delegated, cache_discovery=False)
