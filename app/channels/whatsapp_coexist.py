"""A WhatsApp number that its owner also uses in the WhatsApp Business app: the agent works beside the owner.

Meta sends the app's chat history, saved contacts and the owner's own replies ("echoes"). The agent only ever
answers an incoming message, and the company's answer rules decide whether it answers at all.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import chat as shared
from app.channels import whatsapp
from app.channels.voice_transfer import hours_of, within_hours
from app.db.models import Conversation, Job, WhatsAppContact, WhatsAppNumber, Widget, utcnow
from app.db.repositories import add_message
from app.knowledge.sanitize import clean_text
from app.queue.jobs import WHATSAPP_UPDATE

logger = logging.getLogger(__name__)

OWNER = "Owner (phone)"
ZONE = "Asia/Jerusalem"
DEFAULT_RULES = {
    "who": "new",  # or "all"
    "delay_minutes": 2,
    "quiet_hours": 12,
    "known_on_reply": False,  # the owner's reply makes the person a known contact
    "outside_hours": {"enabled": False, "days": [0, 1, 2, 3, 4], "from": "09:00", "to": "17:00"},
}
HISTORY_DECLINED = 2593109
NOT_TEXT = "[a message that is not text]"
_WINDOW = timedelta(hours=24)


def rules_of(number: WhatsAppNumber) -> dict:
    return {**DEFAULT_RULES, **(number.rules or {})}


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _at(seconds) -> datetime:
    return min(datetime.fromtimestamp(int(seconds), timezone.utc), utcnow())


def _phone(value) -> str:
    return re.sub(r"\D", "", str(value or "")).lstrip("0")[:40]


# --- the sync request, once, right after connecting ---


async def request_sync(session: AsyncSession, number: WhatsAppNumber, token: str) -> None:
    """Ask Meta for the saved contacts and the chat history. Allowed once, within 24 hours of connecting."""
    state = {}
    for name, sync_type in (("contacts", "smb_app_state_sync"), ("history", "history")):
        try:
            answer = await whatsapp.call(
                token, "POST", f"{number.phone_number_id}/smb_app_data",
                {"messaging_product": "whatsapp", "sync_type": sync_type},
            )
            state[name] = {"state": "requested", "request_id": str(answer.get("request_id") or "")}
        except whatsapp.WhatsAppError as exc:
            logger.warning("WhatsApp %s sync was not requested for company %s: %s", sync_type, number.company_id, exc)
            state[name] = {"state": "failed"}
    number.sync = state
    await session.commit()


# --- contacts ---


async def contact_of(session: AsyncSession, number: WhatsAppNumber, phone: str) -> WhatsAppContact | None:
    return await session.scalar(
        select(WhatsAppContact).where(WhatsAppContact.bot_id == number.id, WhatsAppContact.phone == phone)
    )


async def contact_for(session: AsyncSession, number: WhatsAppNumber, phone: str) -> WhatsAppContact:
    found = await contact_of(session, number, phone)
    if found is None:
        found = WhatsAppContact(company_id=number.company_id, bot_id=number.id, phone=phone)
        session.add(found)
        await session.flush()
    return found


async def _contacts(session: AsyncSession, number: WhatsAppNumber, phones) -> dict[str, WhatsAppContact]:
    """The stored rows for these phones, with new ones added for the rest."""
    wanted = sorted(phones)
    found: dict[str, WhatsAppContact] = {}
    for start in range(0, len(wanted), 500):
        rows = await session.scalars(
            select(WhatsAppContact).where(
                WhatsAppContact.bot_id == number.id, WhatsAppContact.phone.in_(wanted[start:start + 500])
            )
        )
        found.update({row.phone: row for row in rows})
    for phone in wanted:
        if phone not in found:
            found[phone] = WhatsAppContact(company_id=number.company_id, bot_id=number.id, phone=phone)
            session.add(found[phone])
    return found


def is_known(contact: WhatsAppContact | None) -> bool:
    if contact is None:
        return False
    return contact.known if contact.marked is None else contact.marked


def quiet_until(number: WhatsAppNumber, contact: WhatsAppContact | None) -> datetime | None:
    if contact is None or contact.owner_replied_at is None:
        return None
    until = _utc(contact.owner_replied_at) + timedelta(hours=rules_of(number)["quiet_hours"])
    return until if until > utcnow() else None


# --- history, contacts and echo webhooks ---


async def events(session: AsyncSession, number: WhatsAppNumber, raw: bytes) -> None:
    """The coexistence webhooks in a signed body. They are handled whether or not the agent answers."""
    handlers = {"history": _history, "smb_app_state_sync": _state_sync, "smb_message_echoes": _echoes}
    try:
        changes = [change for entry in json.loads(raw)["entry"] for change in entry["changes"]]
    except (ValueError, KeyError, TypeError):
        return
    for change in changes:
        try:
            handler = handlers.get(change["field"])
            value = change["value"]
            if handler is None or str(value["metadata"]["phone_number_id"]) != number.phone_number_id:
                continue
        except (KeyError, TypeError):
            continue
        for attempt in (1, 2):  # two deliveries at once can add the same contact
            try:
                await handler(session, number, value)
                break
            except IntegrityError:
                await session.rollback()
                await session.refresh(number)
                if attempt == 2:
                    raise


async def _history(session: AsyncSession, number: WhatsAppNumber, value: dict) -> None:
    """Who the owner has chatted with, and when last. No message content is kept.

    A later delivery that only describes an old media file has no "history" and adds nothing.
    """
    connected = _utc(number.created_at)
    latest: dict[str, datetime] = {}
    progress, declined = None, False
    for part in value.get("history") or []:
        try:
            declined = declined or any(error.get("code") == HISTORY_DECLINED for error in part.get("errors") or [])
            done = (part.get("metadata") or {}).get("progress")
            if done is not None:
                progress = max(progress or 0, int(done))
            threads = part.get("threads") or []
        except (ValueError, TypeError, AttributeError):
            continue
        for thread in threads:
            try:
                phone = _phone(thread.get("id") or (thread.get("context") or {}).get("wa_id"))
                times = [_at(message["timestamp"]) for message in thread.get("messages") or []]
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            # Someone who first wrote after connecting is still new.
            if phone and times and min(times) < connected:
                latest[phone] = max(times)
    for phone, row in (await _contacts(session, number, latest)).items():
        row.known = True
        row.last_at = max(_utc(row.last_at), latest[phone]) if row.last_at else latest[phone]
    state = dict(number.sync or {})
    history = dict(state.get("history") or {})
    if declined:
        history["state"] = "declined"
    elif progress is not None:
        history["progress"] = max(progress, history.get("progress") or 0)  # chunks may arrive out of order
        history["state"] = "done" if history["progress"] >= 100 else "receiving"
    if history:
        number.sync = {**state, "history": history}
    await session.commit()


async def _state_sync(session: AsyncSession, number: WhatsAppNumber, value: dict) -> None:
    """Every saved contact is known. The name is only shown to staff. Removing a contact keeps it known."""
    changes: dict[str, tuple[str, str]] = {}
    for item in value.get("state_sync") or []:
        try:
            if item["type"] != "contact":
                continue
            contact = item["contact"]
            phone = _phone(contact.get("phone_number"))
            name = clean_text(str(contact.get("full_name") or contact.get("first_name") or "")).strip()[:200]
            if phone:
                changes[phone] = (str(item.get("action") or ""), name)
        except (KeyError, TypeError, AttributeError):
            continue
    added = {phone: name for phone, (action, name) in changes.items() if action == "add"}
    for phone, row in (await _contacts(session, number, added)).items():
        row.known, row.name = True, added[phone]
    for phone, (action, _name) in changes.items():
        if action == "remove" and (row := await contact_of(session, number, phone)) is not None:
            row.name = ""
    if value.get("state_sync"):  # Meta does not say when the last one has arrived
        state = dict(number.sync or {})
        number.sync = {**state, "contacts": {**(state.get("contacts") or {}), "state": "done"}}
    await session.commit()


def _echo_text(message: dict) -> str:
    kind = str(message["type"])
    body = message.get(kind) or {}
    if kind == "text":
        return clean_text(str(body["body"])).strip()
    caption = clean_text(str(body.get("caption") or "")).strip()
    return f"[{kind}] {caption}".strip()


async def _echoes(session: AsyncSession, number: WhatsAppNumber, value: dict) -> None:
    """The owner answered from the phone: stop any waiting reply, start the quiet period, keep it as context."""
    for message in value.get("message_echoes") or []:
        try:
            if message["type"] in {"revoke", "edit", "reaction"}:
                continue
            phone = _phone(message.get("to"))
            message_id, at, text = str(message["id"]), _at(message["timestamp"]), _echo_text(message)
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        job_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"whatsapp:{number.id}:{message_id}"))
        if not phone or not text or await session.get(Job, job_id) is not None:  # Meta may deliver twice
            continue
        row = await contact_for(session, number, phone)
        row.owner_replied_at = max(_utc(row.owner_replied_at), at) if row.owner_replied_at else at
        row.last_at = max(_utc(row.last_at), at) if row.last_at else at
        if rules_of(number)["known_on_reply"]:
            row.known, row.marked = True, None  # also over an earlier "unknown" by staff
        await release(session, number.company_id, phone, answered=True)
        # Written to the conversation by the worker, after the messages it answers.
        await shared.queue_inbound(
            session, WHATSAPP_UPDATE, "whatsapp", number, message_id, phone,
            {"channel": "whatsapp", "echo": True, "text": text, "message_id": message_id},
        )


async def _waiting(session: AsyncSession, company_id: str, phone: str) -> list[Job]:
    """The incoming messages of this chat that are still queued."""
    rows = await session.scalars(
        select(Job).where(Job.kind == WHATSAPP_UPDATE, Job.customer_id == company_id, Job.status == "queued")
    )
    key = shared.chat_key("whatsapp", company_id, phone)
    return [row for row in rows if row.payload.get("chat") == key and not row.payload.get("echo")]


async def _echoed_since(session: AsyncSession, company_id: str, phone: str, since: datetime) -> bool:
    """By when the echo reached us: Meta's own time is in whole seconds, too coarse for this."""
    rows = await session.scalars(
        select(Job).where(Job.kind == WHATSAPP_UPDATE, Job.customer_id == company_id, Job.created_at >= since)
    )
    key = shared.chat_key("whatsapp", company_id, phone)
    return any(row.payload.get("echo") and row.payload.get("chat") == key for row in rows)


async def release(session: AsyncSession, company_id: str, phone: str, *, answered: bool = False) -> None:
    """Run delayed messages now, so nothing waits behind them. answered: a person replied, so the agent will not."""
    for job in await _waiting(session, company_id, phone):
        job.run_after = utcnow()
        if answered:
            job.payload = {**job.payload, "answered": True}
    await session.commit()


# --- the worker ---


async def record_echo(session: AsyncSession, number: WhatsAppNumber, payload: dict) -> None:
    widget = await session.get(Widget, number.widget_id)
    if widget is None:
        return
    conversation, _chat = await _conversation(session, number, widget, str(payload["chat_id"]), "")
    await add_message(
        session, conversation_id=conversation.id, run_id=None, role="staff", type="text",
        content={"text": str(payload["text"]), "author_name": OWNER},
    )


async def _conversation(session: AsyncSession, number: WhatsAppNumber, widget: Widget, phone: str, name: str):
    from app.db.models import WhatsAppChat

    chat = await shared.stored_chat(session, WhatsAppChat, number, widget, phone, name)
    return await shared.open_conversation(session, "whatsapp", widget, chat), chat


async def _stays_quiet(session: AsyncSession, number: WhatsAppNumber, phone: str, at: datetime) -> str:
    """Why the agent does not answer this contact now, or "" when it does."""
    await session.refresh(number)
    contact = await contact_of(session, number, phone)
    if contact is not None:
        await session.refresh(contact)
    rules = rules_of(number)
    hours = rules["outside_hours"]
    if not number.answers:
        return "off"
    if contact is not None and contact.agent_off:
        return "agent off for this contact"
    if rules["who"] == "new" and is_known(contact):
        return "known contact"
    if quiet_until(number, contact):
        return "the owner replied recently"
    if hours["enabled"] and within_hours(hours_of({**hours, "timezone": ZONE})):
        return "inside the owner's hours"
    if utcnow() - at >= _WINDOW:
        return "outside the 24-hour window"
    return ""


async def answer(
    session: AsyncSession, number: WhatsAppNumber, widget: Widget, agent, company, payload: dict,
    *, settings, registry, gemini, agents: dict,
) -> None:
    """One incoming message, once its delay has passed."""
    phone, text, at = str(payload["chat_id"]), str(payload["text"]), _at(payload["at"])
    conversation, chat = await _conversation(session, number, widget, phone, str(payload.get("name") or ""))
    chat.last_inbound_at = max(_utc(chat.last_inbound_at), at) if chat.last_inbound_at else at
    await session.commit()

    async def run() -> str:
        return await shared.visitor_reply(
            session, "whatsapp", chat, conversation, agent, text,
            settings=settings, registry=registry, gemini=gemini, agents=agents,
        )

    async def keep() -> None:
        await add_message(
            session, conversation_id=conversation.id, run_id=None, role="user", type="text",
            content={"text": text or NOT_TEXT},
        )

    if conversation.handled_by == "human":  # the agent says nothing; the team is told as on other channels
        await (run() if text else keep())
        return
    reason = "the owner replied" if payload.get("answered") else await _stays_quiet(session, number, phone, at)
    # A later message that is still waiting gets the one reply, with this one as context.
    if not reason and any(job.payload.get("text") for job in await _waiting(session, number.company_id, phone)):
        reason = "a newer message is waiting"
    if reason:
        logger.info("No WhatsApp reply for company %s: %s", number.company_id, reason)
        await keep()
        return
    try:  # only now: a read mark would hide an unanswered message from the owner
        await whatsapp.mark_read(company.whatsapp_token, company.whatsapp_phone_id, str(payload["message_id"]))
    except whatsapp.WhatsAppError as exc:
        logger.warning("Could not mark a message read for company %s: %s", number.company_id, exc)
    from app.channels.windowed import TEXT_ONLY

    if not text:
        await keep()
        await whatsapp.send_text(company.whatsapp_token, company.whatsapp_phone_id, phone, TEXT_ONLY)
        return
    started = utcnow()
    reply = await run()
    if not reply:
        return
    reason = await _stays_quiet(session, number, phone, at)  # the owner may have answered while the agent wrote
    if not reason and await _echoed_since(session, number.company_id, phone, started):
        reason = "the owner replied"
    if reason:
        current = await session.get(Conversation, chat.conversation_id)
        await add_message(
            session, conversation_id=current.id, run_id=None, role="user", type="event",
            content={"text": f"The agent's reply above was not sent: {reason}."},
        )
        return
    await whatsapp.send_text(company.whatsapp_token, company.whatsapp_phone_id, phone, reply)
