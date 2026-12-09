"""Approvals and changes as Slack messages with buttons, kept in step with decisions made anywhere."""

from __future__ import annotations

import json
import logging

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import slack
from app.config import Settings
from app.db.models import AgentRun, Approval, Conversation, Message, SlackCard, SlackWorkspace, User
from app.queue.jobs import SLACK_CARD, enqueue
from app.security.crypto import decrypt_text

logger = logging.getLogger(__name__)

APPROVAL, CHANGES = "approval", "changes"
# (English, Hebrew)
WORDS = {
    "needs": ("This needs approval", "נדרש אישור"),
    "made": ("Changes made", "בוצעו שינויים"),
    "approve": ("Approve", "אישור"),
    "reject": ("Reject", "דחייה"),
    "accept": ("Accept", "קבלה"),
    "open": ("Open in the staff app", "פתיחה באפליקציית הצוות"),
    "approved": ("✅ Approved by {who}", "✅ אושר על ידי {who}"),
    "rejected": ("❌ Rejected by {who}", "❌ נדחה על ידי {who}"),
    "accepted_changes": ("✅ Accepted by {who}", "✅ התקבל על ידי {who}"),
    "executed": ("Done.", "בוצע."),
    "failed": ("It failed.", "הפעולה נכשלה."),
    "o_accepted": ("accepted", "התקבל"),
    "o_reverted": ("reverted", "בוטל"),
    "o_conflict": ("not reverted, changed since", "לא בוטל, השתנה מאז"),
    "o_cant_undo": ("can't be undone", "לא ניתן לביטול"),
    "o_failed": ("revert failed", "הביטול נכשל"),
}


def hebrew(text: str | None) -> bool:
    return any("֐" <= char <= "׿" for char in text or "")


def word(key: str, in_hebrew: bool) -> str:
    return WORDS[key][1 if in_hebrew else 0]


def _section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": slack.split(text, 2900)[0] if text.strip() else "-"}}


def _buttons(ref_id: str, in_hebrew: bool, *choices: tuple[str, str, str]) -> dict:
    return {
        "type": "actions",
        "elements": [
            {"type": "button", "action_id": action, "value": ref_id, "style": style,
             "text": {"type": "plain_text", "text": word(label, in_hebrew)}}
            for action, label, style in choices
        ],
    }


def _link(settings: Settings, conversation_id: str, in_hebrew: bool) -> dict:
    base = (settings.public_base_url or "http://127.0.0.1:8000").rstrip("/")
    url = f"{base}/app/chat?conversation={conversation_id}"
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": f"<{url}|{word('open', in_hebrew)}>"}]}


async def _name(session: AsyncSession, user_id: str | None) -> str:
    user = await session.get(User, user_id) if user_id else None
    return slack.escape(user.name if user else (user_id or "-"))


async def _render(session: AsyncSession, settings: Settings, card: SlackCard) -> tuple[str, list[dict]] | None:
    """The message as it should look now: its fallback text and its blocks."""
    he = card.hebrew
    link = _link(settings, card.conversation_id, he)
    if card.kind == APPROVAL:
        row = await session.get(Approval, card.ref_id, populate_existing=True)
        if row is None:
            return None
        title = word("needs", he)
        text = f"*{title}*\n{slack.escape(row.summary)}"
        if row.status == "pending":
            buttons = _buttons(row.id, he, ("approve", "approve", "primary"), ("reject", "reject", "danger"))
            return title, [_section(text), buttons, link]
        who = await _name(session, row.decided_by)
        result = word("rejected" if row.status == "rejected" else "approved", he).format(who=who)
        if row.status in ("executed", "failed"):
            result = f"{result}\n{word(row.status, he)}"
        found = row.result if isinstance(row.result, dict) else {}
        note = found.get("error") or found.get("reason")
        if note:
            result = f"{result} {slack.escape(str(note)[:500])}"
        return result.split("\n")[0], [_section(text), _section(result), link]
    message = await session.get(Message, card.ref_id, populate_existing=True)
    if message is None:
        return None
    content = message.content or {}
    lines = []
    for item in content.get("items") or []:
        line = f"• {slack.escape(item['summary'])}"
        if item.get("outcome"):
            note = f" ({slack.escape(item['note'])})" if item.get("note") else ""
            line = f"{line} — *{word('o_' + item['outcome'], he)}*{note}"
        lines.append(line)
    title = word("made", he)
    blocks = [_section(f"*{title}*\n" + "\n".join(lines))]
    decision = content.get("decision")
    if decision:
        who = await _name(session, content.get("decided_by"))
        title = word("accepted_changes" if decision == "accepted" else "rejected", he).format(who=who)
        blocks.append(_section(title))
    else:  # also after a revert that failed, to try again
        blocks.append(_buttons(message.id, he, ("accept", "accept", "primary"), ("revert", "reject", "danger")))
    return title, [*blocks, link]


async def _workspace(session: AsyncSession, conversation: Conversation | None) -> SlackWorkspace | None:
    """The workspace this conversation's thread is in, while it is still connected."""
    if conversation is None or conversation.channel != "slack":
        return None
    workspace = await session.scalar(select(SlackWorkspace).where(SlackWorkspace.company_id == conversation.customer_id))
    if workspace is None or not (conversation.thread_key or "").startswith(f"slack:{workspace.team_id}:"):
        return None
    return workspace


async def card_for(session: AsyncSession, ref_id: str) -> SlackCard | None:
    return await session.scalar(select(SlackCard).where(SlackCard.ref_id == ref_id))


async def post_cards(session: AsyncSession, settings: Settings, conversation_id: str, run_id: str) -> None:
    """Buttons for what this run, and the agents it delegated to, left to decide."""
    conversation = await session.get(Conversation, conversation_id)
    workspace = await _workspace(session, conversation)
    if workspace is None or not run_id:
        return
    token = decrypt_text(settings, workspace.bot_token_enc)
    company_id, in_hebrew = conversation.customer_id, hebrew(conversation.title)
    channel, _, thread_ts = (conversation.channel_address or "").partition(":")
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
        card = SlackCard(
            company_id=company_id, conversation_id=conversation_id, kind=kind, ref_id=ref_id, channel=channel,
            ts="", hebrew=in_hebrew,
        )
        text, blocks = await _render(session, settings, card)
        try:
            sent = await slack.call(
                "chat.postMessage",
                token,
                {"channel": channel, "thread_ts": thread_ts, "text": text, "blocks": json.dumps(blocks, ensure_ascii=False)},
            )
        except slack.SlackError as exc:  # the staff app still has it
            logger.warning("Could not post a Slack card for company %s: %s", company_id, exc)
            continue
        card.ts = str(sent.get("ts") or "")
        session.add(card)
        await session.commit()


async def queue_refresh(session: AsyncSession, ref_id: str) -> None:
    """After a decision or a result. Does nothing for what never reached Slack. The caller commits."""
    card = await card_for(session, ref_id)
    if card is None:
        return
    await enqueue(
        session,
        SLACK_CARD,
        {"card_id": card.id, "chat": f"slack:{card.company_id}:card:{card.id}"},
        customer_id=card.company_id,
        commit=False,
    )


async def refresh_card(session: AsyncSession, settings: Settings, card_id: str) -> None:
    card = await session.get(SlackCard, card_id)
    if card is None:
        return
    workspace = await _workspace(session, await session.get(Conversation, card.conversation_id))
    shown = await _render(session, settings, card) if workspace else None
    if shown is None:
        return
    await slack.call(
        "chat.update",
        decrypt_text(settings, workspace.bot_token_enc),
        {"channel": card.channel, "ts": card.ts, "text": shown[0], "blocks": json.dumps(shown[1], ensure_ascii=False)},
    )
