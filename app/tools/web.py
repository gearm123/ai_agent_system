"""Fetch a public web page and return its main text. Private addresses are blocked."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura

from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext

MAX_BYTES = 1_000_000
MAX_REDIRECTS = 3


def register(registry: Registry) -> None:
    registry.register(ToolSpec(
        name="fetch_web_page",
        description="Fetch the main text of a public http or https page. Refuses private and internal addresses.",
        parameters={
            "type": "object",
            "properties": {"url": {"type": "string", "description": "Absolute http or https URL."}},
            "required": ["url"],
        },
        implementation=fetch_web_page,
        timeout=20,
    ))


async def fetch_web_page(ctx: ToolContext, url: str) -> dict:
    current = url.strip()
    async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
        for _ in range(MAX_REDIRECTS + 1):
            if not await asyncio.to_thread(_is_public_url, current):
                return {"error": "That URL is not allowed."}
            response = await client.get(current, headers={"User-Agent": "bot-system/0.1"})
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("location")
                if not location:
                    return {"error": "Redirect had no location."}
                current = urljoin(current, location)
                continue
            if response.status_code >= 400:
                return {"error": f"Page returned {response.status_code}"}
            raw = response.content[:MAX_BYTES]
            text = trafilatura.extract(raw, url=current) or ""
            return {"url": current, "text": text[: ctx.settings.tool_result_max_chars]}
    return {"error": "Too many redirects."}


def _is_public_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.strip(".").lower()
    if host in {"localhost", "metadata.google.internal"} or host.endswith(".local"):
        return False
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, parsed.port or 80)
        except socket.gaierror:
            return False
        addresses = []
        for info in infos:
            try:
                addresses.append(ipaddress.ip_address(info[4][0]))
            except ValueError:
                return False
    if not addresses:
        return False
    return all(not _blocked(ip) for ip in addresses)


def _blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )
