"""Approvals and changes as Teams Adaptive Cards, kept in step with decisions made anywhere."""

from __future__ import annotations

import logging

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import teams
from app.channels.slack_cards import APPROVAL, CHANGES, hebrew, word
from app.config import Settings
from app.db.models import AgentRun, Approval, Conversation, Message, TeamsCard, TeamsTenant, User
from app.queue.jobs import TEAMS_CARD, enqueue

logger = logging.getLogger(__name__)


def place(tenant: TeamsTenant | None, conversation: Conversation | None) -> str:
    """The Teams chat or reply chain of this conversation, while its tenant is still linked."""
    if tenant is None or not tenant.tenant_id or conversation is None or conversation.channel != "teams":
        return ""
    prefix = f"teams:{tenant.tenant_id}:"
    key = conversation.thread_key or ""
    return key[len(prefix):] if key.startswith(prefix) else ""


async def tenant_of(session: AsyncSession, company_id: str) -> TeamsTenant | None:
    return await session.scalar(select(TeamsTenant).where(TeamsTenant.company_id == company_id))


def _plain(text: object) -> str:
    return str(text).replace("](", "] (")  # a summary must not make a link


def _block(text: str, **extra) -> dict:
    return {"type": "TextBlock", "text": text, "wrap": True, **extra}


def _button(ref_id: str, action: str, label: str, style: str, he: bool) -> dict:
    return {"type": "Action.Submit", "title": word(label, he), "style": style, "data": {"teams_action": action, "ref_id": ref_id}}


def _activity(settings: Settings, card: TeamsCard, title: str, lines: list[str], actions: list[dict]) -> dict:
    base = (settings.public_base_url or "http://127.0.0.1:8000").rstrip("/")
    link = f"[{word('open', card.hebrew)}]({base}/app/chat?conversation={card.conversation_id})"
    content = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "rtl": bool(card.hebrew),
        "body": [_block(title, weight="Bolder"), *(_block(line) for line in lines), _block(link, size="Small")],
        "actions": actions,
    }
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": content}]}


async def _name(session: AsyncSession, user_id: str | None) -> str:
    user = await session.get(User, user_id) if user_id else None
    return _plain(user.name if user else (user_id or "-"))


async def _render(session: AsyncSession, settings: Settings, card: TeamsCard) -> dict | None:
    """The card as it should look now."""
    he = card.hebrew
    if card.kind == APPROVAL:
        row = await session.get(Approval, card.ref_id, populate_existing=True)
        if row is None:
            return None
        lines = [_plain(row.summary)[:3000]]
        if row.status == "pending":
            buttons = [_button(row.id, "approve", "approve", "positive", he), _button(row.id, "reject", "reject", "destructive", he)]
            return _activity(settings, card, word("needs", he), lines, buttons)
        who = await _name(session, row.decided_by)
        result = word("rejected" if row.status == "rejected" else "approved", he).format(who=who)
        found = row.result if isinstance(row.result, dict) else {}
        note = found.get("error") or found.get("reason")
        lines.append(result)
        if row.status in ("executed", "failed"):
            lines.append(word(row.status, he))
        if note:
            lines.append(_plain(note)[:500])
        return _activity(settings, card, word("needs", he), lines, [])
    message = await session.get(Message, card.ref_id, populate_existing=True)
    if message is None:
        return None
    content = message.content or {}
    lines = []
    for item in content.get("items") or []:
        line = f"• {_plain(item['summary'])}"
        if item.get("outcome"):
            note = f" ({_plain(item['note'])})" if item.get("note") else ""
            line = f"{line} — **{word('o_' + item['outcome'], he)}**{note}"
        lines.append(line)
    decision, buttons = content.get("decision"), []
    if decision:
        who = await _name(session, content.get("decided_by"))
        lines.append(word("accepted_changes" if decision == "accepted" else "rejected", he).format(who=who))
    else:  # also after a revert that failed, to try again
        buttons = [_button(message.id, "accept", "accept", "positive", he), _button(message.id, "revert", "reject", "destructive", he)]
    return _activity(settings, card, word("made", he), lines, buttons)


async def card_for(session: AsyncSession, ref_id: str) -> TeamsCard | None:
    return await session.scalar(select(TeamsCard).where(TeamsCard.ref_id == ref_id))


async def post_cards(session: AsyncSession, settings: Settings, conversation_id: str, run_id: str) -> None:
    """Buttons for what this run, and the agents it delegated to, left to decide."""
    conversation = await session.get(Conversation, conversation_id)
    if conversation is None or conversation.channel != "teams" or not run_id:
        return
    tenant = await tenant_of(session, conversation.customer_id)
    chat_id = place(tenant, conversation)
    if not chat_id:
        return
    company_id, service_url, in_hebrew = conversation.customer_id, tenant.service_url, hebrew(conversation.title)
    runs = [run_id, *(await session.scalars(select(AgentRun.id).where(AgentRun.parent_run_id == run_id)))]
    changes = await session.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id, Message.type == "changes", Message.run_id.in_(runs))
        .order_by(Message.seq)
    )
    wanted = [(CHANGES, row.id) for row in changes if not (row.content or {}).get("decision")]
    approvals = await session.scalars(
        select(Approval)
        .where(
            Approval.customer_id == company_id,
            Approval.status == "pending",
            Approval.run_id.in_(runs),
            or_(Approval.conversation_id == conversation_id, Approval.parent_conversation_id == conversation_id),
        )
        .order_by(Approval.created_at)
    )
    wanted += [(APPROVAL, row.id) for row in approvals]
    for kind, ref_id in wanted:
        if await card_for(session, ref_id) is not None:
            continue
        card = TeamsCard(
            company_id=company_id, conversation_id=conversation_id, kind=kind, ref_id=ref_id, chat_id=chat_id,
            activity_id="", hebrew=in_hebrew,
        )
        try:
            card.activity_id = await teams.send(settings, service_url, chat_id, await _render(session, settings, card))
        except teams.TeamsError as exc:  # the staff app still has it
            logger.warning("Could not post a Teams card for company %s: %s", company_id, exc)
            continue
        session.add(card)
        await session.commit()


async def queue_refresh(session: AsyncSession, ref_id: str) -> None:
    """After a decision or a result. Does nothing for what never reached Teams. The caller commits."""
    card = await card_for(session, ref_id)
    if card is None:
        return
    await enqueue(
        session,
        TEAMS_CARD,
        {"card_id": card.id, "chat": f"teams:{card.company_id}:card:{card.id}"},
        customer_id=card.company_id,
        commit=False,
    )


async def refresh_card(session: AsyncSession, settings: Settings, card_id: str) -> None:
    card = await session.get(TeamsCard, card_id)
    if card is None:
        return
    tenant = await tenant_of(session, card.company_id)
    if not place(tenant, await session.get(Conversation, card.conversation_id)):
        return
    shown = await _render(session, settings, card)
    if shown is not None:
        await teams.update(settings, tenant.service_url, card.chat_id, card.activity_id, shown)
