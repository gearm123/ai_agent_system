"""Encrypt company secrets at rest. The key is the server's ENCRYPTION_KEY."""

from __future__ import annotations

import base64
import hashlib
import json

from cryptography.fernet import Fernet, InvalidToken

from app.config import Settings


def _fernet(settings: Settings) -> Fernet:
    secret = (settings.encryption_key or settings.api_key or "dev-local-key").strip()
    digest = hashlib.sha256(secret.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_text(settings: Settings, value: str) -> str:
    if not value:
        return ""
    return _fernet(settings).encrypt(value.encode()).decode()


def decrypt_text(settings: Settings, value: str) -> str:
    if not value:
        return ""
    try:
        return _fernet(settings).decrypt(value.encode()).decode()
    except InvalidToken:
        if value.startswith("gAAAA"):
            raise
        return value


def encrypt_secrets(settings: Settings, secrets: dict[str, str]) -> str:
    cleaned = {key: value for key, value in secrets.items() if value}
    if not cleaned:
        return ""
    return encrypt_text(settings, json.dumps(cleaned))


def decrypt_secrets(settings: Settings, token: str) -> dict[str, str]:
    raw = decrypt_text(settings, token)
    if not raw:
        return {}
    loaded = json.loads(raw)
    if not isinstance(loaded, dict):
        return {}
    return {str(key): str(value) for key, value in loaded.items()}
