"""The two checks every Meta webhook makes, with the company's own verify token and app secret."""

from __future__ import annotations

import hashlib
import hmac

from fastapi import HTTPException, Request
from fastapi.responses import PlainTextResponse

from app.security.crypto import decrypt_text


def handshake(request: Request, row) -> PlainTextResponse:
    """Meta's challenge when the webhook URL is saved there."""
    asked = request.query_params
    expected = decrypt_text(request.app.state.settings, row.verify_token_enc) if row else ""
    given = asked.get("hub.verify_token", "")
    if not expected or asked.get("hub.mode") != "subscribe" or not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Unknown webhook.")
    return PlainTextResponse(asked.get("hub.challenge", ""))


async def signed_body(request: Request, row, signature: str | None) -> bytes:
    """The raw body, once X-Hub-Signature-256 shows Meta sent it."""
    raw = await request.body()
    secret = decrypt_text(request.app.state.settings, row.app_secret_enc) if row else ""
    expected = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if not secret or not hmac.compare_digest((signature or "").encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Unknown webhook.")
    return raw
