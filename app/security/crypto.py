"""Encrypt company secrets at rest. The key is the server's ENCRYPTION_KEY.

Without one the key comes from API_KEY. Values written that way stay readable after ENCRYPTION_KEY is set.
"""

from __future__ import annotations

import base64
import hashlib
import json

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.config import Settings


def _derive(secret: str) -> Fernet:
    digest = hashlib.sha256(secret.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _fernet(settings: Settings) -> Fernet:
    """The key new values are encrypted with."""
    return _derive(settings.encryption_key.strip() or settings.api_key.strip() or "dev-local-key")


def _old_fernet(settings: Settings) -> Fernet | None:
    """The API_KEY key, when ENCRYPTION_KEY has taken its place."""
    new, old = settings.encryption_key.strip(), settings.api_key.strip()
    return _derive(old) if new and old and new != old else None


def reencrypted(settings: Settings, value: str) -> str | None:
    """The value under the current key, if only the old key reads it. Otherwise None."""
    old = _old_fernet(settings)
    if old is None or not value.startswith("gAAAA"):
        return None
    try:
        _fernet(settings).decrypt(value.encode())
        return None
    except InvalidToken:
        return _fernet(settings).encrypt(old.decrypt(value.encode())).decode()


def encrypt_text(settings: Settings, value: str) -> str:
    if not value:
        return ""
    return _fernet(settings).encrypt(value.encode()).decode()


def decrypt_text(settings: Settings, value: str) -> str:
    if not value:
        return ""
    keys = [key for key in (_fernet(settings), _old_fernet(settings)) if key is not None]
    try:
        return MultiFernet(keys).decrypt(value.encode()).decode()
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
