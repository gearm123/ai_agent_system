"""Google credentials that act as one Workspace user. Drive does not use this."""

from __future__ import annotations

import json

from app.config import Settings


class GoogleNotConfigured(RuntimeError):
    pass


def delegated_service(settings: Settings, scopes: list[str], api: str, version: str):
    if not settings.google_delegated:
        raise GoogleNotConfigured(
            "Google is not configured. Set GOOGLE_SERVICE_ACCOUNT_JSON and GOOGLE_DELEGATED_USER."
        )
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    info = json.loads(settings.google_service_account_json)
    credentials = service_account.Credentials.from_service_account_info(info, scopes=scopes)
    delegated = credentials.with_subject(settings.google_delegated_user.strip())
    return build(api, version, credentials=delegated, cache_discovery=False)
