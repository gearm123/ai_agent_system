"""The Twilio API. A company has one Twilio connection (SMS now, voice later). Errors never carry the auth token."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re

import httpx

BASE = "https://api.twilio.com/2010-04-01"
_PHONE = re.compile(r"\+[1-9]\d{6,14}")


class TwilioError(RuntimeError):
    pass


def phone_number(value: str) -> str:
    """The number as Twilio writes it (+972501234567), or "" when it is not one."""
    cleaned = re.sub(r"[\s\-().]", "", str(value or ""))
    return cleaned if _PHONE.fullmatch(cleaned) else ""


def signature(token: str, url: str, params: dict[str, str]) -> str:
    """X-Twilio-Signature: HMAC-SHA1 of the URL followed by the form fields in name order."""
    text = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    return base64.b64encode(hmac.new(token.encode(), text.encode(), hashlib.sha1).digest()).decode()


async def call(account_sid: str, token: str, method: str, path: str, data: dict | None = None) -> dict:
    """path is under the account, such as Messages.json. data is the query of a GET and the form of a POST."""
    try:
        async with httpx.AsyncClient(timeout=20, auth=(account_sid, token)) as client:
            response = await client.request(
                method, f"{BASE}/Accounts/{account_sid}/{path}", **({"params": data} if method == "GET" else {"data": data})
            )
        body = response.json()
    except Exception as exc:
        raise TwilioError(f"Twilio request failed: {type(exc).__name__}") from None
    if response.status_code >= 300 or not isinstance(body, dict):
        reason = body.get("message") if isinstance(body, dict) else None
        raise TwilioError(f"Twilio request failed: {reason or response.status_code}")
    return body
