"""The caller's address, for rate limits.

A client can send any forwarding header it likes. A proxy appends the address it saw to the end,
so only the end of the list is read, and only when a proxy is known to be in front.
"""

from __future__ import annotations

import ipaddress

from fastapi import Request


def client_ip(request: Request) -> str:
    settings = request.app.state.settings
    header = settings.client_ip_header.strip() or ("x-forwarded-for" if settings.render else "")
    if header:
        hops = [part.strip() for value in request.headers.getlist(header) for part in value.split(",")]
        back = max(1, settings.trusted_proxy_hops)
        if len(hops) >= back:
            try:
                return str(ipaddress.ip_address(hops[-back]))
            except ValueError:
                pass
    return (request.client.host if request.client else "") or "unknown"
