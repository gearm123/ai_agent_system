"""Public chat for a company's customers. The widget key and a contact session replace an access key."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels.adapters import ChannelNotConfigured, send_email
from app.companies import load_company, overlay
from app.core.runner import run_agent
from app.db.models import Contact, Conversation, Customer, Message, Widget
from app.db.repositories import create_conversation, customer_agent_names, list_messages
from app.deps import get_session
from app.schemas import InputDocument
from app.widgets import (
    adopt_guest_chats,
    frame_ancestors,
    guest_contact,
    new_login_code,
    open_secret,
    open_session,
    origin_allowed,
    read_identity,
    session_by_token,
    store_login_code,
    take_login_code,
    verified_contact,
)
from app.widgets.limits import RateLimiter

router = APIRouter()
CHAT_FILE = Path(__file__).resolve().parents[2] / "static" / "chat" / "index.html"
ADMIN_EMBED_FILE = Path(__file__).resolve().parents[2] / "static" / "chat" / "admin-embed.js"
WIDGET_FILE = Path(__file__).resolve().parents[2] / "static" / "chat" / "widget.js"

VISIBLE = {
    ("user", "text"): "customer",
    ("model", "text"): "agent",
    ("staff", "text"): "team",
    ("user", "event"): "event",
}


HANDOFF_VISITOR_TEXT = "I've passed this to our team, someone will get back to you here."


class SessionIn(BaseModel):
    identity: str | None = None


class EmailIn(BaseModel):
    email: str = Field(min_length=3)


class VerifyIn(BaseModel):
    email: str = Field(min_length=3)
    code: str = Field(min_length=4, max_length=8)


class NewChatIn(BaseModel):
    context: dict | None = None


class PublicMessageIn(BaseModel):
    text: str = Field(min_length=1)
    documents: list[InputDocument] = Field(default_factory=list)
    context: dict | None = None


def _limiter(request: Request) -> RateLimiter:
    limiter = getattr(request.app.state, "public_limiter", None)
    if limiter is None:
        limiter = RateLimiter()
        request.app.state.public_limiter = limiter
    return limiter


def _client_ip(request: Request) -> str:
    if request.client is None:
        return "unknown"
    return request.client.host or "unknown"


def _mark_cors(request: Request) -> None:
    if request.headers.get("origin"):
        request.state.public_cors = True


async def _widget(session: AsyncSession, public_key: str | None) -> Widget:
    key = (public_key or "").strip()
    if not key:
        raise HTTPException(status_code=401, detail="A widget key is required.")
    result = await session.execute(select(Widget).where(Widget.public_key == key, Widget.active.is_(True)))
    row = result.scalars().first()
    if row is None:
        raise HTTPException(status_code=404, detail="Widget not found.")
    return row


async def _guard(request: Request, widget: Widget, session_token: str | None = None) -> None:
    host = request.url.netloc
    if not origin_allowed(request.headers.get("origin"), host, widget.allowed_origins or []):
        raise HTTPException(status_code=403, detail="This site cannot use this chat.")
    _mark_cors(request)
    limiter = _limiter(request)
    if not limiter.allow("ip:" + _client_ip(request), 60, 60):
        raise HTTPException(status_code=429, detail="Too many requests.")
    if session_token and not limiter.allow("session:" + session_token[:24], 30, 60):
        raise HTTPException(status_code=429, detail="Too many requests.")


def _contact_out(contact: Contact) -> dict:
    return {"name": contact.name, "email": contact.email, "is_guest": contact.is_guest}


def _config(widget: Widget) -> dict:
    branding = widget.branding or {}
    return {
        "public_key": widget.public_key,
        "agent_name": widget.agent_name,
        "branding": branding,
        "greeting": widget.greeting,
        "language": widget.language or "en",
        "allow_guests": widget.allow_guests,
        "customer_signin": widget.customer_signin,
        "display_mode": widget.display_mode,
        "auto_open": widget.auto_open,
        "auto_open_delay": widget.auto_open_delay,
        "teaser_text": widget.teaser_text,
        "launcher_label": widget.launcher_label,
        "handoff_mode": widget.handoff_mode,
    }


async def _require_session(
    session: AsyncSession,
    widget: Widget,
    raw_token: str | None,
) -> tuple[Contact, object]:
    row = await session_by_token(session, widget, raw_token)
    if row is None:
        raise HTTPException(status_code=401, detail="Sign in again.")
    contact = await session.get(Contact, row.contact_id)
    if contact is None or contact.company_id != widget.company_id:
        raise HTTPException(status_code=401, detail="Sign in again.")
    return contact, row


def _agent_context(contact: Contact, supplied: dict | None) -> dict:
    """Page context is kept. The buyer id always comes from the verified contact."""
    context = dict(supplied or {})
    context.pop("customer_id", None)
    context.pop("buyer_id", None)
    if contact.buyer_id:
        context["customer_id"] = contact.buyer_id
    return context


def _visible_message(row: Message) -> dict | None:
    kind = VISIBLE.get((row.role, row.type))
    if kind is None:
        return None
    content = row.content or {}
    if content.get("staff_only"):
        return None
    if kind == "event" and str(content.get("text") or "").startswith("Notified the team"):
        return None
    documents = []
    for item in content.get("documents") or []:
        if isinstance(item, dict) and item.get("name"):
            documents.append({"name": item.get("name")})
    created = row.created_at
    text = str(content.get("text") or "")
    if kind == "event" and text.startswith("Passed to the team"):
        text = HANDOFF_VISITOR_TEXT
    elif kind == "event" and text.startswith("Claimed by "):
        first = text[len("Claimed by "):].rstrip(".").strip().split(" ")[0]
        text = f"{first} from our team joined the chat." if first else "Someone from our team joined the chat."
    return {
        "id": row.id,
        "seq": row.seq,
        "role": kind,
        "text": text,
        "author_name": content.get("author_name") or "",
        "documents": documents,
        "created_at": created.isoformat() if created else "",
    }


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


@router.get("/public/widgets/{public_key}/config")
async def widget_config(
    public_key: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    widget = await _widget(session, public_key)
    await _guard(request, widget)
    company = await session.get(Customer, widget.company_id)
    return {**_config(widget), "company_name": company.name if company else ""}


@router.post("/public/widgets/{public_key}/session")
async def start_session(
    public_key: str,
    body: SessionIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_session_token: str | None = Header(default=None),
) -> dict:
    widget = await _widget(session, public_key)
    await _guard(request, widget, x_session_token)
    current = await session_by_token(session, widget, x_session_token) if x_session_token else None
    if body.identity:
        try:
            claims = read_identity(open_secret(request.app.state.settings, widget.identity_secret_enc), body.identity)
        except ValueError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        contact = await verified_contact(
            session,
            widget,
            buyer_id=claims["buyer_id"],
            email=claims["email"] or None,
            name=claims["name"],
        )
        await adopt_guest_chats(session, guest_session=current, signed_contact=contact)
        if current is not None and current.contact_id == contact.id:
            token = x_session_token
        else:
            token = await open_session(session, contact, widget)
        return {"token": token, "contact": _contact_out(contact)}
    if not widget.allow_guests:
        raise HTTPException(status_code=403, detail="Sign in to use this chat.")
    if current is not None:
        contact = await session.get(Contact, current.contact_id)
        if contact is not None:
            return {"token": x_session_token, "contact": _contact_out(contact)}
    contact = await guest_contact(session, widget)
    token = await open_session(session, contact, widget)
    return {"token": token, "contact": _contact_out(contact)}


@router.post("/public/widgets/{public_key}/email-code")
async def email_code(
    public_key: str,
    body: EmailIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    widget = await _widget(session, public_key)
    await _guard(request, widget)
    email = body.email.strip().lower()
    if "@" not in email:
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    limiter = _limiter(request)
    if not limiter.allow("code:" + widget.id + ":" + email, 5, 3600):
        raise HTTPException(status_code=429, detail="Too many codes were requested.")
    company = await load_company(session, request.app.state.settings, widget.company_id)
    bound = overlay(request.app.state.settings, company)
    code = new_login_code()
    try:
        await send_email(
            bound,
            email,
            f"Your sign-in code is {code}. It expires in 10 minutes.",
            {"subject": "Your sign-in code"},
        )
    except ChannelNotConfigured as exc:
        raise HTTPException(status_code=400, detail="Email sign-in is not configured.") from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail="The code could not be sent.") from exc
    await store_login_code(session, widget, email, code)
    return {"status": "sent"}


@router.post("/public/widgets/{public_key}/email-verify")
async def email_verify(
    public_key: str,
    body: VerifyIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_session_token: str | None = Header(default=None),
) -> dict:
    widget = await _widget(session, public_key)
    await _guard(request, widget, x_session_token)
    email = body.email.strip().lower()
    if not await take_login_code(session, widget, email, body.code.strip()):
        raise HTTPException(status_code=401, detail="That code is not valid.")
    contact = await verified_contact(session, widget, buyer_id=None, email=email, name=email.split("@", 1)[0])
    current = await session_by_token(session, widget, x_session_token) if x_session_token else None
    await adopt_guest_chats(session, guest_session=current, signed_contact=contact)
    if current is not None and current.contact_id == contact.id:
        token = x_session_token
    else:
        token = await open_session(session, contact, widget)
    return {"token": token, "contact": _contact_out(contact)}


async def _scoped(
    request: Request,
    session: AsyncSession,
    x_widget_key: str | None,
    x_session_token: str | None,
) -> tuple[Widget, Contact, object]:
    widget = await _widget(session, x_widget_key)
    await _guard(request, widget, x_session_token)
    contact, row = await _require_session(session, widget, x_session_token)
    return widget, contact, row


@router.get("/public/conversations")
async def list_public_conversations(
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_widget_key: str | None = Header(default=None),
    x_session_token: str | None = Header(default=None),
) -> dict:
    widget, contact, row = await _scoped(request, session, x_widget_key, x_session_token)
    stmt = select(Conversation).where(
        Conversation.customer_id == widget.company_id,
        Conversation.contact_id == contact.id,
        Conversation.parent_conversation_id.is_(None),
    )
    if contact.is_guest:
        stmt = stmt.where(Conversation.contact_session_id == row.id)
    stmt = stmt.order_by(Conversation.updated_at.desc()).limit(50)
    rows = list((await session.execute(stmt)).scalars())
    return {
        "contact": _contact_out(contact),
        "conversations": [
            {
                "id": item.id,
                "title": item.title or "",
                "status": item.status,
                "handled_by": item.handled_by,
                "updated_at": item.updated_at.isoformat() if item.updated_at else "",
            }
            for item in rows
        ],
    }


@router.post("/public/conversations")
async def start_public_conversation(
    body: NewChatIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_widget_key: str | None = Header(default=None),
    x_session_token: str | None = Header(default=None),
) -> dict:
    widget, contact, row = await _scoped(request, session, x_widget_key, x_session_token)
    conversation = await create_conversation(
        session,
        customer_id=widget.company_id,
        agent_name=widget.agent_name,
        user_id=None,
        trigger="chat",
        title=None,
    )
    conversation.contact_id = contact.id
    conversation.contact_session_id = row.id
    conversation.channel = "web"
    await session.commit()
    return {"id": conversation.id, "title": "", "status": conversation.status, "handled_by": conversation.handled_by}


async def _owned(
    session: AsyncSession,
    widget: Widget,
    contact: Contact,
    session_row,
    conversation_id: str,
) -> Conversation:
    conversation = await session.get(Conversation, conversation_id)
    if (
        conversation is None
        or conversation.customer_id != widget.company_id
        or conversation.contact_id != contact.id
        or conversation.parent_conversation_id is not None
    ):
        raise HTTPException(status_code=404, detail="Conversation not found.")
    if contact.is_guest and conversation.contact_session_id != session_row.id:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return conversation


@router.get("/public/conversations/{conversation_id}/messages")
async def public_messages(
    conversation_id: str,
    request: Request,
    since: str | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
    x_widget_key: str | None = Header(default=None),
    x_session_token: str | None = Header(default=None),
) -> dict:
    widget, contact, row = await _scoped(request, session, x_widget_key, x_session_token)
    conversation = await _owned(session, widget, contact, row, conversation_id)
    cutoff = None
    if since:
        try:
            cutoff = datetime.fromisoformat(since.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="since must be a time.") from exc
        cutoff = _aware(cutoff)
    visible = []
    for message in await list_messages(session, conversation.id):
        if cutoff is not None and _aware(message.created_at) <= cutoff:
            continue
        item = _visible_message(message)
        if item is not None:
            visible.append(item)
    return {
        "handled_by": conversation.handled_by,
        "status": conversation.status,
        "title": conversation.title or "",
        "messages": visible,
    }


def _step_label(name: str) -> str:
    """A friendly, generic label for the tool being called. Never the tool name itself."""
    for operation, label in (
        ("read_items", "reading"),
        ("read_item", "reading"),
        ("list_items", "checking"),
        ("search_knowledge", "searching"),
        ("search_items", "searching"),
        ("search_notes", "searching"),
    ):
        if name == operation or name.startswith(operation + "_"):
            return label
    if name.startswith(("get_", "search_")):
        return "checking"
    return "thinking"


@router.get("/public/conversations/{conversation_id}/progress")
async def public_progress(
    conversation_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_widget_key: str | None = Header(default=None),
    x_session_token: str | None = Header(default=None),
) -> dict:
    """What the agent is doing right now, as one generic word. Own conversation only."""
    widget = await _widget(session, x_widget_key)
    if not origin_allowed(request.headers.get("origin"), request.url.netloc, widget.allowed_origins or []):
        raise HTTPException(status_code=403, detail="This site cannot use this chat.")
    _mark_cors(request)
    contact, row = await _require_session(session, widget, x_session_token)
    if not _limiter(request).allow("progress:" + row.id, 120, 60):
        raise HTTPException(status_code=429, detail="Too many requests.")
    conversation = await _owned(session, widget, contact, row, conversation_id)
    messages = await list_messages(session, conversation.id)
    start = 0
    for index, message in enumerate(messages):
        if message.role == "user" and message.type in {"text", "event"}:
            start = index + 1
    recent = messages[start:]
    answered = {str((m.content or {}).get("id") or "") for m in recent if m.type == "function_response"}
    for message in reversed(recent):
        if message.type != "function_call":
            continue
        call = message.content or {}
        call_id = str(call.get("id") or "")
        if not call_id or call_id not in answered:
            return {"step": _step_label(str(call.get("name") or ""))}
    return {"step": "thinking"}


@router.post("/public/conversations/{conversation_id}/messages")
async def send_public_message(
    conversation_id: str,
    body: PublicMessageIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
    x_widget_key: str | None = Header(default=None),
    x_session_token: str | None = Header(default=None),
) -> dict:
    widget, contact, row = await _scoped(request, session, x_widget_key, x_session_token)
    if not _limiter(request).allow("send:" + row.id, 20, 60):
        raise HTTPException(status_code=429, detail="Too many messages.")
    conversation = await _owned(session, widget, contact, row, conversation_id)
    enabled = await customer_agent_names(session, widget.company_id)
    agent = request.app.state.agents.get(widget.agent_name)
    if enabled is None or agent is None or widget.agent_name not in enabled:
        raise HTTPException(status_code=404, detail="This chat is not available.")
    if len(body.documents) > 5:
        raise HTTPException(status_code=400, detail="Attach up to 5 files.")
    try:
        result = await run_agent(
            session=session,
            agent=agent,
            settings=request.app.state.settings,
            registry=request.app.state.registry,
            gemini=request.app.state.gemini,
            agents=request.app.state.agents,
            customer_id=widget.company_id,
            conversation_id=conversation.id,
            user_id=None,
            message=body.text.strip(),
            task=None,
            documents=[item.model_dump() for item in body.documents],
            context=_agent_context(contact, body.context),
            trigger="chat",
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result.conversation_id != conversation.id:
        opened = await session.get(Conversation, result.conversation_id)
        if opened is not None:
            opened.contact_id = contact.id
            opened.contact_session_id = row.id
            opened.channel = "web"
            await session.commit()
    return {
        "id": result.conversation_id,
        "reply": result.reply,
        "status": result.status,
        "handled_by": result.handled_by,
    }


@router.get("/c/{public_key}", include_in_schema=False)
async def chat_page(
    public_key: str,
    request: Request,
    mode: str = Query(default="hosted"),
    session: AsyncSession = Depends(get_session),
) -> FileResponse:
    widget = await _widget(session, public_key)
    await _guard(request, widget)
    headers = {}
    if mode in {"embed", "bubble"}:
        headers["Content-Security-Policy"] = frame_ancestors(widget.allowed_origins or [])
    else:
        headers["Content-Security-Policy"] = "frame-ancestors 'self'"
    return FileResponse(CHAT_FILE, headers=headers)


@router.get("/widget.js", include_in_schema=False)
async def widget_script() -> FileResponse:
    return FileResponse(WIDGET_FILE, media_type="application/javascript")


@router.get("/admin-embed.js", include_in_schema=False)
async def admin_embed_script() -> FileResponse:
    return FileResponse(ADMIN_EMBED_FILE, media_type="application/javascript")


def public_cors(request: Request, response: Response) -> Response:
    if getattr(request.state, "public_cors", False):
        origin = request.headers.get("origin") or ""
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Widget-Key, X-Session-Token"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return response
