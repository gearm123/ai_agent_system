"""The Bot Framework: the check on incoming requests, the Connector API, markdown for Teams, and the app package."""

from __future__ import annotations

import io
import json
import re
import struct
import time
import zipfile
import zlib
from urllib.parse import quote, urlparse

import httpx
import jwt

from app.channels import slack
from app.config import Settings

OPENID_URL = "https://login.botframework.com/v1/.well-known/openidconfiguration"
ISSUER = "https://api.botframework.com"
SCOPE = "https://api.botframework.com/.default"
CHANNEL_ID = "msteams"
# Where an outgoing token may be sent. Not all of trafficmanager.net: anyone can register a name there.
SERVICE_HOSTS = ("smba.trafficmanager.net", "smba.infra.gcc.teams.microsoft.com")
SERVICE_SUFFIX = ".botframework.com"
MAX_MESSAGE = 8000  # Teams limits a message to about 28 KB, and Hebrew takes two bytes a letter
KEYS_SECONDS, KEYS_RETRY_SECONDS, LEEWAY = 24 * 3600, 300, 300
_CODE = re.compile(r"(```.*?```|`[^`\n]*`)", re.DOTALL)

_keys: dict = {"at": 0.0, "keys": {}}
_tokens: dict[tuple[str, str], tuple[str, float]] = {}


class TeamsError(RuntimeError):
    pass


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=30)


def allowed_service_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or parsed.username or parsed.password or port not in (None, 443):
        return False
    return host in SERVICE_HOSTS or host.endswith(SERVICE_SUFFIX)


async def _signing_keys(kid: str) -> dict | None:
    age = time.time() - _keys["at"]
    if age > KEYS_SECONDS or (kid not in _keys["keys"] and age > KEYS_RETRY_SECONDS):
        try:
            async with _client() as client:
                config = (await client.get(OPENID_URL)).raise_for_status().json()
                found = (await client.get(config["jwks_uri"])).raise_for_status().json()
            _keys.update(at=time.time(), keys={key["kid"]: key for key in found["keys"] if "kid" in key})
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise TeamsError(f"Could not read the Bot Framework keys: {type(exc).__name__}") from None
    return _keys["keys"].get(kid)


async def verified(authorization: str | None, app_id: str, service_url: str) -> bool:
    """The Bot Framework signed this request for our bot, for a Teams message with this serviceUrl."""
    scheme, _, token = (authorization or "").partition(" ")
    if not app_id or scheme.lower() != "bearer" or not token:
        return False
    try:
        key = await _signing_keys(str(jwt.get_unverified_header(token).get("kid") or ""))
        if key is None or CHANNEL_ID not in (key.get("endorsements") or []):
            return False
        claims = jwt.decode(
            token,
            jwt.PyJWK(key, algorithm="RS256").key,
            algorithms=["RS256"],
            audience=app_id,
            issuer=ISSUER,
            leeway=LEEWAY,
            options={"require": ["exp", "iss", "aud"]},
        )
    except jwt.PyJWTError:
        return False
    signed_url = claims.get("serviceurl") or claims.get("serviceUrl")
    return signed_url == service_url


async def _token(settings: Settings) -> str:
    app_id = settings.teams_bot_app_id.strip()
    tenant = settings.teams_bot_tenant_id.strip() or "botframework.com"  # the shared one is for multi-tenant bots
    held = _tokens.get((app_id, tenant))
    if held and held[1] > time.time():
        return held[0]
    try:
        async with _client() as client:
            answer = await client.post(
                f"https://login.microsoftonline.com/{quote(tenant, safe='')}/oauth2/v2.0/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": app_id,
                    "client_secret": settings.teams_bot_app_password.strip(),
                    "scope": SCOPE,
                },
            )
        found = answer.raise_for_status().json()
        token = str(found["access_token"])
        _tokens[(app_id, tenant)] = (token, time.time() + int(found.get("expires_in") or 3600) - LEEWAY)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise TeamsError(f"Could not get a Bot Framework token: {type(exc).__name__}") from None
    return token


async def _call(settings: Settings, method: str, service_url: str, path: str, body: dict | None = None) -> dict:
    if not allowed_service_url(service_url):
        raise TeamsError("Not a Bot Framework address.")
    headers = {"Authorization": f"Bearer {await _token(settings)}"}
    try:
        async with _client() as client:
            answer = await client.request(method, f"{service_url.rstrip('/')}{path}", json=body, headers=headers)
        answer.raise_for_status()
        return answer.json() if answer.content else {}
    except (httpx.HTTPError, ValueError) as exc:
        raise TeamsError(f"Teams {method} failed: {type(exc).__name__}") from None


def _conversation(chat_id: str) -> str:
    return f"/v3/conversations/{quote(chat_id, safe=':@;=')}"


async def send(settings: Settings, service_url: str, chat_id: str, activity: dict) -> str:
    """A new message in a chat or, when the id names one, a reply chain. Returns its id."""
    sent = await _call(settings, "POST", service_url, f"{_conversation(chat_id)}/activities", activity)
    return str(sent.get("id") or "")


async def update(settings: Settings, service_url: str, chat_id: str, activity_id: str, activity: dict) -> None:
    path = f"{_conversation(chat_id)}/activities/{quote(activity_id, safe=':')}"
    await _call(settings, "PUT", service_url, path, {**activity, "id": activity_id})


async def member(settings: Settings, service_url: str, chat_id: str, user_id: str) -> dict:
    return await _call(settings, "GET", service_url, f"{_conversation(chat_id)}/members/{quote(user_id, safe=':')}")


async def say(settings: Settings, service_url: str, chat_id: str, text: str) -> None:
    """Markdown as Teams shows it, in as many messages as it takes."""
    for piece in slack.split(markdown(text), MAX_MESSAGE):
        await send(settings, service_url, chat_id, {"type": "message", "textFormat": "markdown", "text": piece})


def _tables(text: str) -> str:
    """Teams chat shows no tables, so one is kept as aligned text."""
    return re.sub(r"(?m)(?:^[ \t]*\|.*\|[ \t]*(?:\n|$)){2,}", lambda m: f"```\n{m[0].rstrip()}\n```\n", text)


def _plain(text: str) -> str:
    text = text.replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"(?m)^&gt;", ">", text)  # a quote stays a quote
    text = re.sub(r"!\[([^\]\n]*)\]\((https?://[^\s)]+)\)", lambda m: f"[{m[1] or m[2]}]({m[2]})", text)
    text = re.sub(r"(?m)^#{1,6}[ \t]+(.+?)[ \t#]*$", lambda m: f"**{m[1].replace('**', '')}**", text)
    # A single line break is lost in Teams, except between list items.
    return re.sub(r"(?<=[^\n])\n(?!\n|[ \t]*(?:[-*+]|\d+\.)[ \t])", "\n\n", text)


def markdown(text: str) -> str:
    """Code is left as it is."""
    parts = _CODE.split(_tables(text.replace("\r\n", "\n")))
    return "".join(part if index % 2 else _plain(part) for index, part in enumerate(parts)).strip()


def _png(size: int, pixel) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\x00" + b"".join(bytes(pixel(x / size, y / size)) for x in range(size)) for y in range(size))
    head = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def _in_bubble(x: float, y: float) -> bool:
    body = 0.2 <= x <= 0.8 and 0.25 <= y <= 0.65
    tail = 0.3 <= x <= 0.45 and 0.65 < y <= 0.65 + (0.45 - x)
    return body or tail


def app_package(settings: Settings) -> bytes:
    """The zip a company uploads to Teams. The manifest names the platform's one bot."""
    app_id = settings.teams_bot_app_id.strip()
    base = (settings.public_base_url or "http://127.0.0.1:8000").rstrip("/")
    manifest = {
        "$schema": "https://developer.microsoft.com/json-schemas/teams/v1.17/MicrosoftTeams.schema.json",
        "manifestVersion": "1.17",
        "version": "1.0.0",
        "id": app_id,
        "developer": {"name": "Staff Assistant", "websiteUrl": base, "privacyUrl": base, "termsOfUseUrl": base},
        "name": {"short": "Staff Assistant", "full": "Company staff assistant"},
        "description": {"short": "The company's assistant for staff.", "full": "Staff talk to the company's assistant in Teams."},
        "icons": {"color": "color.png", "outline": "outline.png"},
        "accentColor": "#2F4B7C",
        "bots": [{"botId": app_id, "scopes": ["personal", "team", "groupChat"], "supportsFiles": False, "isNotificationOnly": False}],
        "validDomains": [],
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, indent=2))
        archive.writestr("color.png", _png(192, lambda x, y: (255, 255, 255, 255) if _in_bubble(x, y) else (47, 75, 124, 255)))
        archive.writestr("outline.png", _png(32, lambda x, y: (255, 255, 255, 255 if _in_bubble(x, y) else 0)))
    return out.getvalue()
