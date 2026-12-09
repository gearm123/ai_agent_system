"""The Slack Web API, the signature check, and markdown as Slack's mrkdwn."""

from __future__ import annotations

import hashlib
import hmac
import re
import time

import httpx

API = "https://slack.com/api/"
AUTHORIZE_URL = "https://slack.com/oauth/v2/authorize"
SCOPES = ("app_mentions:read", "chat:write", "im:history", "im:read", "im:write", "users:read", "users:read.email")
MAX_AGE = 5 * 60
MAX_MESSAGE = 3500  # Slack cuts or splits long texts; this stays well below its limit
_CODE = re.compile(r"(```.*?```|`[^`\n]*`)", re.DOTALL)


class SlackError(RuntimeError):
    pass


async def call(method: str, token: str = "", data: dict | None = None) -> dict:
    """One Web API method. Every method used here accepts a form post."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            answer = (await client.post(API + method, data=data or {}, headers=headers)).json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SlackError(f"Slack {method} failed: {type(exc).__name__}") from None
    if not answer.get("ok"):
        raise SlackError(f"Slack {method} failed: {str(answer.get('error') or 'unknown error')[:100]}")
    return answer


def signed(secret: str, timestamp: str | None, body: bytes, signature: str | None, now: float | None = None) -> bool:
    """Slack signed this request, and not more than five minutes ago."""
    if not secret or not timestamp or not timestamp.isdigit() or not signature:
        return False
    if abs((now or time.time()) - int(timestamp)) > MAX_AGE:
        return False
    expected = "v0=" + hmac.new(secret.encode(), b"v0:" + timestamp.encode() + b":" + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _inline(text: str) -> str:
    text = re.sub(r"!?\[([^\]\n]+)\]\((https?://[^\s)]+)\)", lambda m: f"<{m[2]}|{m[1].replace('|', '/')}>", text)
    text = re.sub(r"(?m)^([ \t]*)[-*+][ \t]+", "\\1• ", text)
    # Bold is marked first with \x01, so the italic rule does not read its stars.
    text = re.sub(r"(?m)^#{1,6}[ \t]+(.+?)[ \t#]*$", lambda m: f"\x01{m[1].replace('**', '')}\x01", text)
    text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__", lambda m: f"\x01{m[1] or m[2]}\x01", text)
    text = re.sub(r"(?<![*\w])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![*\w])", r"_\1_", text)
    text = re.sub(r"~~(.+?)~~", r"~\1~", text)
    return text.replace("\x01", "*")


def mrkdwn(text: str) -> str:
    """Markdown as Slack writes it. Code is left as it is."""
    parts = _CODE.split(_escape(text))
    for index, part in enumerate(parts):
        if index % 2 == 0:
            parts[index] = _inline(part)
        elif part.startswith("```"):
            parts[index] = re.sub(r"^```[A-Za-z0-9_+-]+\n", "```\n", part)  # Slack shows a language name as code
    return "".join(parts)


def split(text: str, size: int = MAX_MESSAGE) -> list[str]:
    """Pieces no longer than size, cut at a line or a space. A code block stays marked as code in each piece."""
    pieces: list[str] = []
    rest = text.strip()
    while len(rest) > size:
        room = size - 4  # for the closing fence
        cut = max(rest.rfind("\n", 0, room), 0) or max(rest.rfind(" ", 0, room), 0)
        if cut < size // 2:
            cut = room
        piece, rest = rest[:cut].rstrip(), rest[cut:].lstrip("\n ")
        if piece.count("```") % 2:
            piece, rest = f"{piece}\n```", f"```\n{rest}"
        pieces.append(piece)
    if rest:
        pieces.append(rest)
    return pieces
