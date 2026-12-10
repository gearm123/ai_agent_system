"""Work the web process must not do while an HTTP request is open."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels.adapters import ChannelNotConfigured, send_email, send_telegram, send_whatsapp
from app.channels.deliver import send_to_conversation
from app.channels.lead_mail import lead_mail_settings
from app.companies import current_company, load_company, overlay
from app.config import Settings
from app.core.approvals import enqueue_follow_up, execute_approval, publish_approval_event
from app.core.backup import run_backup
from app.core.handoff import LEAD_TEMPLATE, STAFF_EMAIL_TEMPLATES, lead_email_failed, send_staff_email_by_gmail
from app.core.registry import Registry
from app.core.types import AgentConfig
from app.db.models import Conversation, Notification, Reminder, utcnow
from app.db.repositories import add_message
from app.llm.gemini_client import GeminiClient
from app.notifications.service import notify
from app.queue.jobs import BACKUP_DATABASE, DELIVER_WEBHOOK, LINE_SEND, LINE_UPDATE, META_SEND, META_UPDATE, RESUME_RUN, SIGNIN_EMAIL, SLACK_ACTION, SLACK_CARD, SLACK_EVENT, SMS_SEND, SMS_UPDATE, TEAMS_ACTION, TEAMS_CARD, TEAMS_EVENT, TELEGRAM_SEND, TELEGRAM_UPDATE, WHATSAPP_SEND, WHATSAPP_UPDATE, enqueue
from app.security.crypto import decrypt_text

logger = logging.getLogger(__name__)


@dataclass
class WorkerContext:
    settings: Settings
    registry: Registry
    gemini: GeminiClient
    agents: dict[str, AgentConfig]
    worker_id: str
    handoff_checked_at: datetime | None = None
    isolate_syncs: bool = False  # the served worker runs each source sync in a child process


async def handle_backup(session: AsyncSession, _payload: dict, ctx: WorkerContext) -> None:
    if not await run_backup(session, ctx.settings):
        raise RuntimeError("Database backup did not run.")


async def handle_webhook(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.core.webhooks import deliver

    await deliver(session, ctx.settings, payload["delivery_id"])


async def handle_signin_email(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    bound = ctx.settings
    if payload.get("company_id"):
        bound = overlay(ctx.settings, await load_company(session, ctx.settings, payload["company_id"]))
    body = decrypt_text(ctx.settings, payload["body"])
    data = {"subject": payload["subject"]}
    if payload.get("html"):
        data["html"] = decrypt_text(ctx.settings, payload["html"])
    await send_email(bound, payload["to"], body, data)


async def dispatch(session: AsyncSession, job, ctx: WorkerContext) -> None:
    handler = HANDLERS.get(job.kind)
    if handler is None:
        raise RuntimeError(f"Unknown job kind '{job.kind}'.")
    await handler(session, job.payload or {}, ctx)


def _approval_notice(approval) -> str:
    result = approval.result if isinstance(approval.result, dict) else {}
    if approval.action == "email_send" and approval.status == "executed":
        return f"{approval.summary} The email was sent."
    if approval.action == "email_send" and approval.status == "failed":
        to = str(((approval.payload or {}).get("args") or {}).get("to") or "the recipient")
        reason = str(result.get("error") or "the send failed")
        return f"The email to {to} could not be sent: {reason}"
    return f"{approval.summary} Status: {approval.status}."


async def handle_execute_approval(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.db.models import Approval

    approval = await session.get(Approval, payload.get("approval_id"))
    if approval is None:
        raise RuntimeError("Approval not found.")
    if approval.status in {"executed", "rejected", "failed"}:
        return
    from app.core.client_actions import PANE_EDIT_TOOLS

    if approval.action in PANE_EDIT_TOOLS:
        return  # the Word pane applies it when it is open on that document
    company = await load_company(session, ctx.settings, approval.customer_id)
    bound = overlay(ctx.settings, company)
    token = current_company.set(company)
    try:
        approval = await execute_approval(
            session,
            approval,
            decided_by=payload.get("decided_by"),
            registry=ctx.registry,
            settings=bound,
            gemini=ctx.gemini,
            agents=ctx.agents,
        )
    finally:
        current_company.reset(token)
    text = _approval_notice(approval)
    failed_email = approval.action == "email_send" and approval.status == "failed"
    await publish_approval_event(
        session,
        approval,
        text=text,
        template="plain" if failed_email else "approval_finished",
        data={"summary": approval.summary, "status": approval.status},
    )
    await enqueue_follow_up(session, approval)
    await session.commit()
    from app.channels.slack_cards import card_for, post_cards

    if await card_for(session, approval.id) is not None:  # the write it ran may now be reviewed
        conversation_id = approval.parent_conversation_id or approval.conversation_id
        await post_cards(session, ctx.settings, conversation_id, approval.run_id or "")
    from app.channels import teams_cards

    if await teams_cards.card_for(session, approval.id) is not None:
        conversation_id = approval.parent_conversation_id or approval.conversation_id
        await teams_cards.post_cards(session, ctx.settings, conversation_id, approval.run_id or "")


async def handle_notify(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    retry = False
    for notification_id in payload.get("notification_ids") or []:
        row = await session.get(Notification, notification_id)
        if row is None or row.status in {"sent", "failed"}:
            continue
        company = await load_company(session, ctx.settings, row.customer_id)
        bound = overlay(ctx.settings, company)
        token = current_company.set(company)
        row.attempts += 1
        try:
            await _send_channel(bound, row)
            row.status = "sent"
            row.error = None
            row.sent_at = utcnow()
        except ChannelNotConfigured as exc:
            row.status = "failed"
            row.error = str(exc)
        except Exception as exc:
            logger.warning("Notification %s failed (attempt %s): %s", row.id, row.attempts, type(exc).__name__)
            row.error = str(exc)[:2000]
            if row.attempts >= 3:
                row.status = "failed"
            else:
                row.status = "queued"
                retry = True
        finally:
            current_company.reset(token)
        if row.status == "failed" and row.template == LEAD_TEMPLATE:
            logger.warning("Handoff email gave up for company %s.", row.customer_id)
            await lead_email_failed(session, row)
    await session.commit()
    if retry:
        raise RuntimeError("A notification will be retried.")


async def handle_telegram_update(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.telegram_chat import answer_update

    await answer_update(
        session, payload, settings=ctx.settings, registry=ctx.registry, gemini=ctx.gemini, agents=ctx.agents
    )


async def handle_telegram_send(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.telegram_chat import send_reply

    await send_reply(session, ctx.settings, payload)


async def handle_slack_event(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.slack_chat import answer_event

    await answer_event(
        session, payload, settings=ctx.settings, registry=ctx.registry, gemini=ctx.gemini, agents=ctx.agents
    )


async def handle_slack_action(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.slack_chat import decide

    await decide(session, payload, settings=ctx.settings)


async def handle_slack_card(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.slack_cards import refresh_card

    await refresh_card(session, ctx.settings, payload["card_id"])


async def handle_teams_event(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.teams_chat import answer_event

    await answer_event(
        session, payload, settings=ctx.settings, registry=ctx.registry, gemini=ctx.gemini, agents=ctx.agents
    )


async def handle_teams_action(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.teams_chat import decide

    await decide(session, payload, settings=ctx.settings)


async def handle_teams_card(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.teams_cards import refresh_card

    await refresh_card(session, ctx.settings, payload["card_id"])


async def handle_windowed_update(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.windowed import answer_message

    await answer_message(
        session, payload, settings=ctx.settings, registry=ctx.registry, gemini=ctx.gemini, agents=ctx.agents
    )


async def handle_windowed_send(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.windowed import send_reply

    await send_reply(session, ctx.settings, payload)


async def handle_sms_update(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.sms_chat import answer_message

    await answer_message(
        session, payload, settings=ctx.settings, registry=ctx.registry, gemini=ctx.gemini, agents=ctx.agents
    )


async def handle_sms_send(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.sms_chat import send_reply

    await send_reply(session, ctx.settings, payload)


async def handle_line_update(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.line_chat import answer_event

    await answer_event(
        session, payload, settings=ctx.settings, registry=ctx.registry, gemini=ctx.gemini, agents=ctx.agents
    )


async def handle_line_send(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.line_chat import send_reply

    await send_reply(session, ctx.settings, payload)


async def handle_deliver(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    conversation = await session.get(Conversation, payload.get("conversation_id"))
    if conversation is None:
        raise RuntimeError("Conversation not found.")
    company = await load_company(session, ctx.settings, conversation.customer_id)
    bound = overlay(ctx.settings, company)
    token = current_company.set(company)
    try:
        await send_to_conversation(
            conversation, str(payload.get("text") or ""), session=session, settings=bound, approval=payload.get("approval")
        )
    finally:
        current_company.reset(token)


async def handle_fire_reminder(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    reminder = await session.get(Reminder, payload.get("reminder_id"))
    if reminder is None or reminder.status == "sent":
        return
    conversation = await _reminder_conversation(session, reminder)
    await notify(
        session,
        reminder.user_id or "",
        "reminder_due",
        {"text": reminder.text, "summary": reminder.text},
        ["in_app"],
        customer_id=reminder.customer_id,
        conversation_id=conversation.id if conversation else None,
        commit=False,
    )
    plain = f"⏰ Reminder: {reminder.text}"
    if reminder.run_task:
        await enqueue(
            session,
            RESUME_RUN,
            {
                "customer_id": reminder.customer_id,
                # A delegated agent's reminder lives in the chat of the agent the user talks to.
                "agent_name": conversation.agent_name if conversation else reminder.agent_name,
                "conversation_id": conversation.id if conversation else None,
                "user_id": reminder.user_id,
                "message": f"Reminder is due: {reminder.text}",
            },
            customer_id=reminder.customer_id,
            max_attempts=1,
            commit=False,
        )
    elif conversation is not None and (conversation.channel or "web") != "web":
        from app.channels.deliver import push_external

        company = await load_company(session, ctx.settings, conversation.customer_id)
        bound = overlay(ctx.settings, company)
        token = current_company.set(company)
        try:
            await push_external(conversation, plain, session=session, settings=bound)
        finally:
            current_company.reset(token)
    if reminder.recurrence:
        from app.tools.reminders import advance_due, company_zone

        zone = await company_zone(session, ctx.settings, reminder.customer_id)
        reminder.due_at = advance_due(reminder.due_at, reminder.recurrence, utcnow(), zone)
        reminder.status = "pending"
    else:
        reminder.status = "sent"
    if conversation is not None and not reminder.run_task:
        # A "notice" is shown in the chat but is not sent to the model.
        await add_message(
            session, conversation_id=conversation.id, run_id=None, role="model", type="notice", content={"text": plain}
        )
    await session.commit()


async def handle_resume(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.channels.deliver import push_external
    from app.core.runner import run_agent

    agent_name = str(payload.get("agent_name") or "")
    agent = ctx.agents.get(agent_name)
    if agent is None:
        raise RuntimeError(f"Agent '{agent_name}' is not loaded.")
    text = str(payload.get("message") or "")
    conversation = None
    if payload.get("conversation_id"):
        conversation = await session.get(Conversation, payload.get("conversation_id"))
    internal = bool(payload.get("internal"))
    external = conversation is not None and (conversation.channel or "web") != "web"

    async def push(body: str) -> None:
        company = await load_company(session, ctx.settings, conversation.customer_id)
        bound = overlay(ctx.settings, company)
        token = current_company.set(company)
        try:
            await push_external(conversation, body, session=session, settings=bound)
        finally:
            current_company.reset(token)

    if internal and conversation is not None and conversation.handled_by in {"human", "closed"}:
        return
    if external and not internal:
        await push(text)
    done = await run_agent(
        session=session,
        agent=agent,
        settings=ctx.settings,
        registry=ctx.registry,
        gemini=ctx.gemini,
        agents=ctx.agents,
        customer_id=str(payload.get("customer_id") or ""),
        conversation_id=payload.get("conversation_id"),
        user_id=payload.get("user_id"),
        message=text,
        task=None,
        context={**(payload.get("context") or {}), "source": "resume"},
        trigger=str(payload.get("trigger") or "event"),
        internal=internal,
    )
    if external and internal and done.reply:
        await push(done.reply)
    if external:
        from app.channels.slack_cards import post_cards

        await post_cards(session, ctx.settings, done.conversation_id, done.run_id)
        from app.channels import teams_cards

        await teams_cards.post_cards(session, ctx.settings, done.conversation_id, done.run_id)


async def handle_sync(session: AsyncSession, payload: dict, ctx: WorkerContext) -> None:
    from app.knowledge.sync import sync_customer

    customer_id = str(payload.get("customer_id") or "")
    if not customer_id:
        raise RuntimeError("Knowledge sync needs a company.")
    source = payload.get("source") or None
    await sync_customer(session, ctx.settings, ctx.gemini, customer_id, source)


async def _send_channel(settings: Settings, row: Notification) -> None:
    data = row.data or {}
    if row.channel == "in_app":
        return
    if row.channel == "email":
        if await send_staff_email_by_gmail(settings, row):
            return
        if row.template in STAFF_EMAIL_TEMPLATES:
            settings = lead_mail_settings(settings) or settings
        await send_email(settings, str(data.get("to") or data.get("email") or ""), row.body, data)
        return
    if row.channel == "whatsapp":
        await send_whatsapp(settings, str(data.get("phone") or ""), row.body)
        return
    if row.channel == "telegram":
        await send_telegram(settings, str(data.get("telegram_chat_id") or ""), row.body)
        return
    raise ChannelNotConfigured(f"Channel '{row.channel}' is not supported.")


async def _reminder_conversation(session: AsyncSession, reminder: Reminder) -> Conversation | None:
    """The chat the reminder was created in, or the most recent one if that chat is gone."""
    if reminder.conversation_id:
        created_in = await session.get(Conversation, reminder.conversation_id)
        if created_in is not None and created_in.customer_id == reminder.customer_id:
            return created_in
    return await _open_conversation(session, reminder)


async def _open_conversation(session: AsyncSession, reminder: Reminder) -> Conversation | None:
    stmt = select(Conversation).where(
        Conversation.customer_id == reminder.customer_id,
        Conversation.agent_name == reminder.agent_name,
        Conversation.status == "open",
    )
    if reminder.user_id:
        stmt = stmt.where(Conversation.user_id == reminder.user_id)
    stmt = stmt.order_by(Conversation.updated_at.desc()).limit(1)
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


HANDLERS = {
    BACKUP_DATABASE: handle_backup,
    DELIVER_WEBHOOK: handle_webhook,
    SIGNIN_EMAIL: handle_signin_email,
    "execute_approval": handle_execute_approval,
    "notify": handle_notify,
    "deliver_message": handle_deliver,
    "fire_reminder": handle_fire_reminder,
    "resume_run": handle_resume,
    "sync_knowledge": handle_sync,
    TELEGRAM_UPDATE: handle_telegram_update,
    SLACK_EVENT: handle_slack_event,
    SLACK_ACTION: handle_slack_action,
    SLACK_CARD: handle_slack_card,
    TEAMS_EVENT: handle_teams_event,
    TEAMS_ACTION: handle_teams_action,
    TEAMS_CARD: handle_teams_card,
    TELEGRAM_SEND: handle_telegram_send,
    WHATSAPP_UPDATE: handle_windowed_update,
    WHATSAPP_SEND: handle_windowed_send,
    META_UPDATE: handle_windowed_update,
    META_SEND: handle_windowed_send,
    SMS_UPDATE: handle_sms_update,
    SMS_SEND: handle_sms_send,
    LINE_UPDATE: handle_line_update,
    LINE_SEND: handle_line_send,
}
