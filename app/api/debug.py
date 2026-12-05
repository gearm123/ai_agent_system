"""What the server sees about a request, for checking the proxy setup. Platform admins only."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from app.deps import identify, require_actor
from app.security.client_ip import client_ip

router = APIRouter(prefix="/admin/debug", dependencies=[Depends(identify)])


@router.get("/client-ip")
async def show_client_ip(request: Request) -> dict:
    if not require_actor(request.state.actor).platform_admin:
        raise HTTPException(status_code=403, detail="Platform admin role is required.")
    forwarded = request.headers.getlist("x-forwarded-for")
    body = {"client_ip": client_ip(request), "x_forwarded_for": ", ".join(forwarded) if forwarded else None}
    for key, header in (("cf_connecting_ip", "cf-connecting-ip"), ("true_client_ip", "true-client-ip")):
        if header in request.headers:
            body[key] = request.headers[header]
    return body
