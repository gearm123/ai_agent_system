"""A staff member talks to the company's assistant in Slack. Each Slack thread is one staff conversation."""

from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import slack
from app.config import Settings
from app.core.runner import run_agent
from app.db.models import Conversation, SlackWorkspace, User
from app.db.repositories import create_conversation, customer_agent_names
from app.security.crypto import decrypt_text
from app.staff.access import PLATFORM_ROLE

logger = logging.getLogger(__name__)

CHANNEL = "slack"
UNLINKED = (
    "I can't match you to a staff account. The email of your Slack profile must be the same as your staff account's email.",
    "לא מצאתי עבורכם חשבון צוות. כתובת האימייל בפרופיל ה-Slack חייבת להיות זהה לכתובת של חשבון הצוות.",
)
NO_AGENT = ("No assistant is available for your account.", "אין עוזר זמין לחשבון שלכם.")
APPROVAL = (
    "This needs approval before it happens. Open the conversation: {url}",
    "הפעולה דורשת אישור לפני ביצוע. לפתיחת השיחה: {url}",
)


def _say(pair: tuple[str, str], asked: str) -> str:
    return pair[1] if any("֐" <= char <= "׿" for char in asked) else pair[0]


async def _post(token: str, channel: str, thread_ts: str, text: str) -> None:
    for piece in slack.split(text):
        await slack.call("chat.postMessage", token, {"channel": channel, "thread_ts": thread_ts, "text": piece})


async def send_to_thread(session: AsyncSession, settings: Settings, conversation: Conversation, text: str) -> None:
    """A later message for a Slack conversation, such as the answer after an approval. Dropped once disconnected."""
    workspace = await session.scalar(select(SlackWorkspace).where(SlackWorkspace.company_id == conversation.customer_id))
    channel, _, thread_ts = (conversation.channel_address or "").partition(":")
    if workspace is None or not (conversation.thread_key or "").startswith(f"{CHANNEL}:{workspace.team_id}:"):
        return
    await _post(decrypt_text(settings, workspace.bot_token_enc), channel, thread_ts, slack.mrkdwn(text))


async def _staff_user(session: AsyncSession, token: str, company_id: str, slack_user: str) -> User | None:
    found = (await slack.call("users.info", token, {"user": slack_user})).get("user") or {}
    email = str((found.get("profile") or {}).get("email") or "").strip().lower()
    if not email or found.get("deleted") or found.get("is_bot"):
        return None
    return await session.scalar(
        select(User)
        .where(
            User.customer_id == company_id,
            User.active.is_(True),
            User.role != PLATFORM_ROLE,
            func.lower(User.email) == email,
        )
        .order_by(User.id)
        .limit(1)
    )


async def _agent_names(session: AsyncSession, user: User, company_id: str, agents: dict) -> list[str]:
    """The agents this person has in the staff app, its default first."""
    from app.api.staff_app import _allowed_agent

    enabled = await customer_agent_names(session, company_id) or []
    names = [name for name in enabled if name in agents and _allowed_agent(user, name, enabled)]
    return sorted(names, key=lambda name: (name != "office-assistant", name != "orchestrator", agents[name].title))


def _attach(conversation: Conversation, key: str, address: str) -> None:
    conversation.channel = CHANNEL
    conversation.channel_address = address
    conversation.thread_key = key


async def answer_event(session: AsyncSession, payload: dict, *, settings: Settings, registry, gemini, agents: dict) -> None:
    workspace = await session.get(SlackWorkspace, payload.get("bot_id"))
    if workspace is None:  # disconnected while the message waited
        return
    token = decrypt_text(settings, workspace.bot_token_enc)
    company_id, team_id = workspace.company_id, workspace.team_id
    channel, thread_ts, text = str(payload["channel"]), str(payload["thread_ts"]), str(payload["text"])
    user = await _staff_user(session, token, company_id, str(payload["user"]))
    if user is None:
        await _post(token, channel, thread_ts, _say(UNLINKED, text))
        return
    names = await _agent_names(session, user, company_id, agents)
    if not names:
        await _post(token, channel, thread_ts, _say(NO_AGENT, text))
        return
    user_id = user.id
    # A conversation is private to its person, so each person in a shared thread has their own.
    key, address = f"{CHANNEL}:{team_id}:{channel}:{thread_ts}", f"{channel}:{thread_ts}"
    conversation = await session.scalar(
        select(Conversation).where(
            Conversation.customer_id == company_id, Conversation.user_id == user_id, Conversation.thread_key == key
        )
    )
    if conversation is not None and conversation.agent_name not in names:
        conversation.thread_key = None  # this agent was taken away, so the thread starts again
        await session.commit()
        conversation = None
    if conversation is None:
        conversation = await create_conversation(
            session, customer_id=company_id, agent_name=names[0], user_id=user_id, trigger="chat", title=text[:200]
        )
        _attach(conversation, key, address)
        await session.commit()
    conversation_id = conversation.id
    result = await run_agent(
        session=session,
        agent=agents[conversation.agent_name],
        settings=settings,
        registry=registry,
        gemini=gemini,
        agents=agents,
        customer_id=company_id,
        conversation_id=conversation_id,
        user_id=user_id,
        message=text,
        task=None,
        context={},
        trigger="chat",
    )
    if result.conversation_id != conversation_id:  # the old one was closed
        old = await session.get(Conversation, conversation_id)
        old.thread_key = None
        await session.flush()
        _attach(await session.get(Conversation, result.conversation_id), key, address)
        await session.commit()
    if result.reply.strip():
        await _post(token, channel, thread_ts, slack.mrkdwn(result.reply.strip()))
    if result.pending_approvals:
        base = (settings.public_base_url or "http://127.0.0.1:8000").rstrip("/")
        url = f"{base}/app/chat?conversation={result.conversation_id}"
        await _post(token, channel, thread_ts, _say(APPROVAL, text).format(url=url))
