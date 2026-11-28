"""Fail when a Gemini request or API payload contains a test secret."""

from __future__ import annotations

import json
from typing import Any


def dump(payload: Any) -> str:
    return json.dumps(payload, default=str, ensure_ascii=False)


def assert_no_secrets(payload: Any, secrets: list[str]) -> None:
    text = dump(payload)
    for secret in secrets:
        if secret and secret in text:
            raise AssertionError(f"A secret leaked into the payload: {secret[:8]}…")


def assert_request_hides_internals(call: dict, secrets: list[str]) -> None:
    """max_steps, credentials, and raw tokens are not part of a Gemini request."""
    assert_no_secrets(call, secrets)
    text = dump(call)
    assert "max_steps" not in text
    assert "enforce_customer_scope" not in text
    assert "refresh_token" not in text.lower()
    assert "client_secret" not in text.lower()
