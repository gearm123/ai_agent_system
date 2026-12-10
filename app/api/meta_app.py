"""The platform Meta app's one webhook, for every company that uses it. Events are routed by the receiving ID."""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import meta, whatsapp, whatsapp_signup
from app.api.meta_webhook import challenge, verified
from app.db.models import MetaPage, WhatsAppNumber
from app.deps import get_session

logger = logging.getLogger(__name__)

router = APIRouter()

# Meta's "object": the column that says whose event it is, and the code that reads it.
_ROUTES = {
    "page": (MetaPage.page_id, meta.receive),
    "instagram": (MetaPage.instagram_id, meta.receive),
    "whatsapp_business_account": (WhatsAppNumber.phone_number_id, whatsapp.receive),
}


@router.get("/public/meta-app")
async def verify(request: Request) -> PlainTextResponse:
    return challenge(request, request.app.state.settings.meta_webhook_verify_token.strip())


@router.post("/public/meta-app")
async def webhook(
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_hub_signature_256: str | None = Header(default=None),
) -> dict:
    raw = await verified(request, request.app.state.settings.meta_app_secret.strip(), x_hub_signature_256)
    kind, receivers = _receivers(raw)
    if kind not in _ROUTES:
        logger.info("Ignored a Meta webhook event of an unknown kind")
        return {"ok": True}
    column, receive = _ROUTES[kind]
    model = column.class_
    for receiver in receivers:
        # Only connections made for the platform app: a company with its own app has its own webhook.
        row = await session.scalar(select(model).where(column == receiver, model.app_secret_enc == ""))
        if row is None:
            logger.info("Ignored a Meta %s event for %s, which no company has connected", kind, receiver)
            continue
        await receive(request, session, row, raw)
    if kind == "whatsapp_business_account":
        await whatsapp_signup.account_events(session, raw)  # they name the account, not a number
    return {"ok": True}


def _receivers(raw: bytes) -> tuple[str, list[str]]:
    """The event's kind, and each Page ID, Instagram ID or phone number ID it is for."""
    try:
        data = json.loads(raw)
        kind = str(data["object"])
        entries = list(data["entry"])
    except (ValueError, KeyError, TypeError):
        return "", []
    found: dict[str, None] = {}  # in order, once each
    for entry in entries:
        try:
            if kind == "whatsapp_business_account":
                for change in entry["changes"]:
                    number = (change["value"].get("metadata") or {}).get("phone_number_id")
                    if number:
                        found[str(number)] = None
            else:
                found[str(entry["id"])] = None
        except (KeyError, TypeError, AttributeError):
            continue
    return kind, list(found)
