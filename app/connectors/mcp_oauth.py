"""OAuth sign-in for a company's MCP server (the MCP authorization spec): discovery, registration, PKCE, refresh.

Everything about one server's sign-in is an encrypted JSON object in McpServer.secret_enc:
client, server (the authorization server), resource, scope, pending, tokens and status.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx2
from mcp.client.auth import utils as sdk
from mcp.client.auth.oauth2 import PKCEParameters
from mcp.shared.auth import OAuthClientMetadata, OAuthMetadata, ProtectedResourceMetadata
from mcp.shared.auth_utils import check_resource_allowed, resource_url_from_server_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import McpServer, utcnow
from app.security.crypto import decrypt_text, encrypt_text

TIMEOUT = 30.0
EARLY = 60  # refresh this many seconds before the token runs out
_GRANTS = ["authorization_code", "refresh_token"]
_locks: dict[str, asyncio.Lock] = {}


class OAuthError(Exception):
    """A short message that is safe to show: it never carries a code, token or secret."""


def http_client() -> httpx2.AsyncClient:
    return httpx2.AsyncClient(timeout=httpx2.Timeout(TIMEOUT))


def redirect_uri(settings: Settings) -> str:
    base = (settings.public_base_url or "http://127.0.0.1:8000").rstrip("/")
    return f"{base}/mcp-oauth/callback"


def safe_url(url: str) -> bool:
    """https, or plain http to this machine only."""
    parts = urlsplit(url)
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1"})


def load(settings: Settings, server: McpServer) -> dict[str, Any]:
    raw = decrypt_text(settings, server.secret_enc)
    return json.loads(raw) if raw else {}


def store(settings: Settings, server: McpServer, state: dict[str, Any]) -> None:
    server.secret_enc = encrypt_text(settings, json.dumps(state)) if state else ""
    server.updated_at = utcnow()


def status(settings: Settings, server: McpServer) -> str:
    """connected, expired, error, or "" when it was never connected."""
    try:
        state = load(settings, server)
    except Exception:  # such as a value the current key cannot read
        return "error"
    tokens = state.get("tokens")
    if state.get("status") == "expired":
        return "expired"
    if tokens:
        if not tokens.get("refresh") and tokens.get("expires_at") and tokens["expires_at"] <= time.time():
            return "expired"
        return "error" if server.last_error else "connected"
    return "error" if state.get("status") == "error" else ""


async def _discover(http: httpx2.AsyncClient, url: str) -> tuple[ProtectedResourceMetadata | None, OAuthMetadata, str | None]:
    """The protected resource metadata, then its authorization server's metadata."""
    probe = await http.post(
        url,
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        headers={"Accept": "application/json, text/event-stream"},
    )
    pointed = sdk.extract_resource_metadata_from_www_auth(probe)
    scope = sdk.extract_scope_from_www_auth(probe) if probe.status_code == 401 else None
    resource = None
    for address in sdk.build_protected_resource_metadata_discovery_urls(pointed, url):
        if safe_url(address):
            resource = await sdk.handle_protected_resource_response(await http.send(sdk.create_oauth_metadata_request(address)))
        if resource is not None:
            break
    if resource is not None and resource.resource and not check_resource_allowed(
        requested_resource=resource_url_from_server_url(url), configured_resource=str(resource.resource)
    ):
        raise OAuthError("The server's sign-in metadata is for a different address.")
    issuer = str(resource.authorization_servers[0]) if resource is not None else None
    for address in sdk.build_oauth_authorization_server_metadata_discovery_urls(issuer, url):
        if not safe_url(address):
            continue
        keep_going, found = await sdk.handle_auth_metadata_response(await http.send(sdk.create_oauth_metadata_request(address)))
        if found is not None:
            if issuer and not sdk.issuers_match(str(found.issuer), issuer):
                raise OAuthError("The sign-in server's metadata names a different issuer.")
            return resource, found, scope
        if not keep_going:
            break
    raise OAuthError("This server did not publish OAuth sign-in details.")


async def _client(http: httpx2.AsyncClient, settings: Settings, found: OAuthMetadata, old: dict, scope: str | None) -> dict:
    """Our client at this authorization server: the one the admin entered, an earlier registration, or a new one."""
    issuer, callback = str(found.issuer), redirect_uri(settings)
    methods = found.token_endpoint_auth_methods_supported or []
    if old.get("manual"):
        if old.get("issuer") not in (None, issuer):  # never send the secret to another server
            raise OAuthError("The sign-in server changed. Remove this server and add it again.")
        method = "none" if not old.get("secret") else "client_secret_post" if "client_secret_post" in methods else "client_secret_basic"
        return {**old, "issuer": issuer, "method": method}
    if old.get("id") and old.get("issuer") == issuer and old.get("redirect_uri") == callback:
        return old
    if not found.registration_endpoint:
        raise OAuthError(
            "This server does not register apps automatically. Create an app in the provider's developer console with "
            f"the redirect URL {callback}, then remove this server and add it again with the client ID and secret."
        )
    if not safe_url(str(found.registration_endpoint)):
        raise OAuthError("The sign-in server's addresses are not secure.")
    method = next((item for item in ("none", "client_secret_post") if item in methods), "client_secret_basic")
    metadata = OAuthClientMetadata(
        client_name="Staff assistant",
        redirect_uris=[callback],
        grant_types=_GRANTS,
        response_types=["code"],
        token_endpoint_auth_method=method,
        scope=scope,
    )
    request = sdk.create_client_registration_request(found, metadata, issuer)
    try:
        registered = await sdk.handle_registration_response(await http.send(request))
    except Exception as exc:
        raise OAuthError("The sign-in server refused to register this app.") from exc
    return {
        "id": registered.client_id,
        "secret": registered.client_secret or "",
        "method": registered.token_endpoint_auth_method or method,
        "issuer": issuer,
        "redirect_uri": callback,
    }


async def prepare(settings: Settings, server: McpServer, session: AsyncSession) -> None:
    """Discover and register. Stores the result on the server; the caller commits."""
    state = load(settings, server)
    try:
        async with http_client() as http:
            resource, found, challenged = await _discover(http, server.url)
            endpoints = (str(found.authorization_endpoint), str(found.token_endpoint))
            if not all(safe_url(item) for item in endpoints):
                raise OAuthError("The sign-in server's addresses are not secure.")
            if "S256" not in (found.code_challenge_methods_supported or []):
                raise OAuthError("The sign-in server does not support PKCE (S256).")
            scope = sdk.get_client_metadata_scopes(challenged, resource, found, _GRANTS)
            client = await _client(http, settings, found, state.get("client") or {}, scope)
    except httpx2.HTTPError as exc:
        raise OAuthError("Could not reach the server.") from exc
    # Read again: a tool call may have rotated the tokens while we were asking.
    await session.refresh(server, with_for_update=True)
    state = load(settings, server)
    if state.get("server", {}).get("issuer") not in (None, str(found.issuer)):
        state.pop("tokens", None)
    target = ""
    if resource is not None:
        target = str(resource.resource) if resource.resource else resource_url_from_server_url(server.url)
    state.update(
        client=client,
        server={
            "issuer": str(found.issuer),
            "authorization_endpoint": endpoints[0],
            "token_endpoint": endpoints[1],
            "iss_supported": bool(found.authorization_response_iss_parameter_supported),
        },
        resource=target,
        scope=scope or "",
    )
    store(settings, server, state)


def authorize_url(settings: Settings, server: McpServer, signed_state: str) -> str:
    """The consent screen address, after prepare(). Keeps the PKCE verifier with the server; the caller commits."""
    state = load(settings, server)
    pkce = PKCEParameters.generate()
    state["pending"] = {"state": signed_state, "verifier": pkce.code_verifier}
    store(settings, server, state)
    query = {
        "response_type": "code",
        "client_id": state["client"]["id"],
        "redirect_uri": redirect_uri(settings),
        "state": signed_state,
        "code_challenge": pkce.code_challenge,
        "code_challenge_method": "S256",
        **({"scope": state["scope"]} if state["scope"] else {}),
        **({"resource": state["resource"]} if state["resource"] else {}),
    }
    base = state["server"]["authorization_endpoint"]
    return f"{base}{'&' if '?' in base else '?'}{urlencode(query)}"


async def _token_request(state: dict[str, Any], data: dict[str, str]) -> httpx2.Response:
    client = state["client"]
    data = {**data, "client_id": client["id"], **({"resource": state["resource"]} if state.get("resource") else {})}
    headers = {"Accept": "application/json"}
    if client.get("secret") and client.get("method") == "client_secret_basic":
        pair = f"{quote(client['id'], safe='')}:{quote(client['secret'], safe='')}"
        headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
    elif client.get("secret"):
        data["client_secret"] = client["secret"]
    try:
        async with http_client() as http:
            return await http.post(state["server"]["token_endpoint"], data=data, headers=headers)
    except httpx2.HTTPError as exc:
        raise OAuthError("Could not reach the sign-in server.") from exc


def _tokens(response: httpx2.Response, previous_refresh: str = "") -> dict[str, Any]:
    try:
        body = response.json()
        access, lasts = str(body["access_token"]), body.get("expires_in")
        return {
            "access": access,
            "refresh": str(body.get("refresh_token") or previous_refresh),
            "expires_at": int(time.time()) + int(lasts) if lasts else 0,
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise OAuthError("The sign-in server sent an unreadable answer.") from exc


async def finish(settings: Settings, server: McpServer, signed_state: str, code: str, issuer: str | None) -> None:
    """Exchange the code the consent screen returned. The caller commits."""
    state = load(settings, server)
    pending = state.get("pending") or {}
    if pending.get("state") != signed_state:
        raise OAuthError("This sign-in attempt is out of date. Open the link again.")
    expected = state["server"]
    if issuer != expected["issuer"] and (issuer is not None or expected["iss_supported"]):
        raise OAuthError("The sign-in answer came from an unexpected server.")
    response = await _token_request(
        state,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri(settings),
            "code_verifier": pending["verifier"],
        },
    )
    if response.status_code >= 300:
        raise OAuthError("The sign-in server rejected the authorization code.")
    state["tokens"] = _tokens(response)
    state["status"] = ""
    state.pop("pending", None)
    store(settings, server, state)
    server.last_error = ""


def disconnect(settings: Settings, server: McpServer) -> None:
    """Forget the tokens. A client ID and secret the admin entered stay for the next sign-in."""
    client = load(settings, server).get("client") or {}
    store(settings, server, {"client": client} if client.get("manual") else {})
    server.last_error = ""


async def _fresh(
    factory: async_sessionmaker[AsyncSession], settings: Settings, server_id: str, rejected: str
) -> str:
    # The lock and the row lock stop two calls from spending one rotating refresh token.
    async with _locks.setdefault(server_id, asyncio.Lock()), factory() as session:
        server = await session.get(McpServer, server_id, with_for_update=True)
        state = load(settings, server) if server is not None else {}
        tokens = state.get("tokens")
        if not tokens:
            raise OAuthError("This server is not connected.")
        if state.get("status") == "expired":
            raise OAuthError("The sign-in expired. The server needs to be connected again.")
        ends, now = tokens.get("expires_at") or 0, time.time()
        refused = tokens["access"] == rejected
        if not refused and (not ends or ends - EARLY > now):
            return tokens["access"]
        if tokens.get("refresh"):
            response = await _token_request(state, {"grant_type": "refresh_token", "refresh_token": tokens["refresh"]})
            if response.status_code < 300:
                state["tokens"] = _tokens(response, tokens["refresh"])
                store(settings, server, state)
                await session.commit()
                return state["tokens"]["access"]
            if response.status_code not in (400, 401):  # a passing fault: keep the sign-in
                raise OAuthError("The sign-in could not be refreshed. Try again.")
        elif not refused and ends > now:
            return tokens["access"]
        state["status"] = "expired"
        store(settings, server, state)
        await session.commit()
        raise OAuthError("The sign-in expired. The server needs to be connected again.")


async def access_token(
    factory: async_sessionmaker[AsyncSession], settings: Settings, server_id: str, rejected: str = ""
) -> str:
    """A usable access token, refreshed when it ran out or when the server rejected `rejected`."""
    # Shielded: a refresh that is cancelled half way would lose the new refresh token.
    return await asyncio.shield(_fresh(factory, settings, server_id, rejected))
