"""Meta's WhatsApp Embedded Signup for a number that stays in the WhatsApp Business app ("coexistence").

The connect link's page runs Meta's popup and posts back the code and the session info. Such a number is already
registered, so it is never registered here: that would cut off the phone app.
"""

from __future__ import annotations

import json
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.connect_link import WHATSAPP, _platform_browser, _stored, read_link, set_link
from app.channels import meta, whatsapp, whatsapp_coexist
from app.db.models import CustomerConfig, WhatsAppChat, WhatsAppContact, WhatsAppNumber, Widget, new_id, utcnow
from app.deps import get_session
from app.security.crypto import decrypt_text, encrypt_text

logger = logging.getLogger(__name__)

# Under /public/ so a staff cookie in the same browser does not demand a CSRF header. The link is the proof.
router = APIRouter(prefix="/public/whatsapp-signup")

COEXISTENCE_FINISH = "FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING"
TICKET_MINUTES = 30
_REMOVED = {"PARTNER_REMOVED": True, "ACCOUNT_OFFBOARDED": True, "ACCOUNT_RECONNECTED": False}


class SignupIn(BaseModel):
    link: str = Field(max_length=2000)
    code: str = Field(min_length=1, max_length=2000)
    event: str = Field(max_length=100)
    waba_id: str = Field(pattern=r"^\d{5,32}$")
    phone_number_id: str = Field(default="", pattern=r"^(\d{5,32})?$")  # Meta may leave it out


class TicketIn(BaseModel):
    ticket: str = Field(max_length=2000)


def _refuse(status: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status, detail=detail)


async def _find_number(token: str, waba_id: str, phone_number_id: str) -> dict:
    """The signed-up number, read from the account itself, which also proves the token covers it."""
    found = await whatsapp.call(token, "GET", f"{waba_id}/phone_numbers?fields=id,display_phone_number,is_on_biz_app")
    numbers = [item for item in found.get("data") or [] if item.get("id")]
    if phone_number_id:
        numbers = [item for item in numbers if str(item["id"]) == phone_number_id]
    elif len(numbers) > 1:
        numbers = [item for item in numbers if item.get("is_on_biz_app")]
    if len(numbers) != 1:
        raise _refuse(400, "The WhatsApp number could not be identified. Please contact support.")
    return numbers[0]


@router.post("")
async def finish(body: SignupIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    settings = request.app.state.settings
    found = await read_link(session, settings.api_key, body.link, WHATSAPP)
    if found is None:
        raise _refuse(410, "This link is not valid any more. Ask for a new one.")
    company_id = found[0]
    if await _platform_browser(request, session, company_id):
        raise _refuse(403, "You are signed in as a platform admin. Send this link to the customer.")
    if not settings.wa_signup_configured:
        raise _refuse(400, "WhatsApp signup is not configured on this server.")
    if body.event != COEXISTENCE_FINISH:  # any other number would need registering, which this flow never does
        raise _refuse(400, "Only a number already used in the WhatsApp Business app can be connected here.")
    config = await session.get(CustomerConfig, company_id)
    widget = await session.get(Widget, _stored(config, WHATSAPP).get("widget_id") or "")
    row = await session.scalar(select(WhatsAppNumber).where(WhatsAppNumber.company_id == company_id))
    if widget is None or widget.company_id != company_id or row is not None:  # a link never replaces a connection
        raise _refuse(409, "This company already has a WhatsApp connection, or the link is incomplete.")
    try:
        token = await meta.access_token({  # the code lives for 5 minutes
            "client_id": settings.meta_app_id.strip(),
            "client_secret": settings.meta_app_secret.strip(),
            "code": body.code,
        })
        number = await _find_number(token, body.waba_id, body.phone_number_id)
        phone_id = str(number["id"])
        if await session.scalar(select(WhatsAppNumber.id).where(WhatsAppNumber.phone_number_id == phone_id)):
            raise _refuse(409, "This number is already connected to another company.")
        # Without this Meta sends the account's messages nowhere, so a failure means not connected.
        await whatsapp.call(token, "POST", f"{body.waba_id}/subscribed_apps")
    except (meta.MetaError, whatsapp.WhatsAppError) as exc:
        logger.warning("WhatsApp signup failed for company %s: %s", company_id, exc)
        raise _refuse(400, "WhatsApp was not connected. Please try again.") from None
    row = WhatsAppNumber(
        id=new_id(), company_id=company_id, widget_id=widget.id, phone_number_id=phone_id, waba_id=body.waba_id,
        token_enc=encrypt_text(settings, token), app_secret_enc="", verify_token_enc="",
        display_number=str(number.get("display_phone_number") or "")[:40],
        coexistence=True, answers=False,
    )
    session.add(row)
    set_link(config, keep=False, platform=WHATSAPP)  # one connection per link
    await session.commit()
    await whatsapp_coexist.request_sync(session, row, token)  # Meta allows this only in the first 24 hours
    # Only the page that connected gets this, to undo it. It is encrypted and short-lived.
    ticket = encrypt_text(settings, json.dumps([row.id, int(time.time()) + TICKET_MINUTES * 60]))
    return {"display_number": row.display_number, "ticket": ticket}


@router.post("/disconnect")
async def disconnect(body: TicketIn, request: Request, session: AsyncSession = Depends(get_session)) -> dict:
    try:
        if not body.ticket.startswith("gAAAA"):  # decrypt_text passes other text through
            raise ValueError("not a ticket")
        row_id, expires = json.loads(decrypt_text(request.app.state.settings, body.ticket))
        if expires <= time.time():
            raise ValueError("expired")
    except Exception:
        raise _refuse(410, "This page has expired.") from None
    await session.execute(delete(WhatsAppChat).where(WhatsAppChat.bot_id == row_id))
    await session.execute(delete(WhatsAppContact).where(WhatsAppContact.bot_id == row_id))
    await session.execute(delete(WhatsAppNumber).where(WhatsAppNumber.id == row_id))
    await session.commit()
    return {"deleted": True}


async def account_events(session: AsyncSession, raw: bytes) -> None:
    """The business unlinked or relinked us in its phone app. The body's signature was already checked."""
    try:
        changes = [change for entry in json.loads(raw)["entry"] for change in entry["changes"]]
    except (ValueError, KeyError, TypeError):
        return
    for change in changes:
        try:
            if change["field"] != "account_update":
                continue
            value = change["value"]
            event = str(value["event"])
            waba_id = str(value["waba_info"]["waba_id"])
        except (KeyError, TypeError):
            continue
        logger.info("WhatsApp account_update %s", event)
        if event not in _REMOVED:
            continue
        rows = await session.scalars(
            select(WhatsAppNumber).where(WhatsAppNumber.waba_id == waba_id, WhatsAppNumber.coexistence.is_(True))
        )
        for row in rows:
            row.removed = _REMOVED[event]
            row.updated_at = utcnow()
    await session.commit()
