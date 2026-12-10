"""Take one company's data out as files, or remove the company and everything it owns."""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    CompanyApiConnection, CompanyRecord, AgentRun, Approval, ApprovalPolicy, ChangeRecord, CompanyKey, Contact, ContactSession, Conversation, Customer,
    CustomerAgent, CustomerConfig, CustomerConnection, CustomerSource, Draft, EmailLoginCode, GeminiCall, IndexedItem,
    Job, KnowledgeChunk, McpServer, MemoryNote, Message, Notification, Reminder, RunEvent, Schedule, SourceItem, SourceMap,
    SkippedChat, SlackCard, SlackWorkspace, TeamsCard, TeamsTenant, SourceSync, SyncCost, StaffLoginToken, StaffSession, SmsChat, SmsOptOut, LineChat, LineConnection, TelegramBot, TelegramChat, ToolCallRecord, TwilioConnection, UploadedItem, User, UserSource, VoiceCall, WhatsAppChat, WhatsAppContact, WhatsAppNumber, MetaChat, MetaPage, Widget,
)
from app.staff.access import PLATFORM_ROLE

# Never exported: stored secrets, tokens and their hashes. Embeddings are left out as noise.
_PRIVATE_COLUMNS = {"refresh_token", "token_hash", "code_hash", "key_hash", "webhook_secret_hash", "embedding"}
_PRIVATE_KEYS = ("password", "secret", "api_key", "apikey", "authorization", "access_token", "refresh_token")


def _scrub(value: Any) -> Any:
    """Drop secret-looking entries from stored JSON, such as a request body or an API response."""
    if isinstance(value, dict):
        return {
            key: _scrub(item) for key, item in value.items()
            if str(key).lower() != "token" and not any(word in str(key).lower() for word in _PRIVATE_KEYS)
        }
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    return value


async def _rows(session: AsyncSession, model: type, *where: Any) -> list[dict]:
    found = (await session.execute(select(model).where(*where))).scalars()
    return [
        {
            column.key: _scrub(getattr(row, column.key))
            for column in model.__mapper__.column_attrs
            if column.key not in _PRIVATE_COLUMNS and not column.key.endswith("_enc")
        }
        for row in found
    ]


async def export_company(session: AsyncSession, company_id: str) -> bytes:
    """A ZIP of JSON files with this company's data and none of its stored secrets."""
    chats = select(Conversation.id).where(Conversation.customer_id == company_id)
    settings = {
        name: await _rows(session, model, column == company_id)
        for name, model, column in (
            ("company", Customer, Customer.id),
            ("config", CustomerConfig, CustomerConfig.customer_id),
            ("agents", CustomerAgent, CustomerAgent.customer_id),
            ("sources", CustomerSource, CustomerSource.customer_id),
            ("connections", CustomerConnection, CustomerConnection.customer_id),
            ("widgets", Widget, Widget.company_id),
            ("mcp_servers", McpServer, McpServer.company_id),
            ("api_connections", CompanyApiConnection, CompanyApiConnection.customer_id),
            ("slack_workspaces", SlackWorkspace, SlackWorkspace.company_id),
            ("teams_tenants", TeamsTenant, TeamsTenant.company_id),
            ("telegram_bots", TelegramBot, TelegramBot.company_id),
            ("telegram_chats", TelegramChat, TelegramChat.company_id),
            ("whatsapp_numbers", WhatsAppNumber, WhatsAppNumber.company_id),
            ("whatsapp_chats", WhatsAppChat, WhatsAppChat.company_id),
            ("whatsapp_contacts", WhatsAppContact, WhatsAppContact.company_id),
            ("twilio_connections", TwilioConnection, TwilioConnection.company_id),
            ("sms_chats", SmsChat, SmsChat.company_id),
            ("sms_opt_outs", SmsOptOut, SmsOptOut.company_id),
            ("line_connections", LineConnection, LineConnection.company_id),
            ("line_chats", LineChat, LineChat.company_id),
            ("meta_pages", MetaPage, MetaPage.company_id),
            ("meta_chats", MetaChat, MetaChat.company_id),
            ("users", User, User.customer_id),
            ("approval_policies", ApprovalPolicy, ApprovalPolicy.customer_id),
            ("schedules", Schedule, Schedule.customer_id),
            ("memory_notes", MemoryNote, MemoryNote.customer_id),
        )
    }
    files = {
        "conversations": await _rows(session, Conversation, Conversation.customer_id == company_id),
        "messages": await _rows(session, Message, Message.conversation_id.in_(chats)),
        "agent_runs": await _rows(session, AgentRun, AgentRun.customer_id == company_id),
        "change_records": await _rows(session, ChangeRecord, ChangeRecord.company_id == company_id),
        "knowledge_items": {
            "uploaded_items": await _rows(session, UploadedItem, UploadedItem.customer_id == company_id),
            "source_items": await _rows(session, SourceItem, SourceItem.customer_id == company_id),
            "chunks": await _rows(session, KnowledgeChunk, KnowledgeChunk.customer_id == company_id),
            "company_records": await _rows(session, CompanyRecord, CompanyRecord.customer_id == company_id),
        },
        "settings": settings,
    }
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(f"{name}.json", json.dumps(content, ensure_ascii=False, indent=1, default=str))
    return packed.getvalue()


async def delete_company(session: AsyncSession, company_id: str) -> None:
    """Remove the company and all its rows, uploaded files included. All of it commits together or not at all."""
    chats = select(Conversation.id).where(Conversation.customer_id == company_id)
    widgets = select(Widget.id).where(Widget.company_id == company_id)
    contacts = select(Contact.id).where(Contact.company_id == company_id)
    people = select(User.id).where(User.customer_id == company_id, User.role != PLATFORM_ROLE)

    async def run(statement: Any) -> None:
        await session.execute(statement.execution_options(synchronize_session=False))

    try:
        # Platform admins stay; they only lose their link to this company.
        await run(update(StaffSession).where(StaffSession.customer_id == company_id, StaffSession.platform_admin.is_(True)).values(customer_id=None))
        await run(update(User).where(User.customer_id == company_id, User.role == PLATFORM_ROLE).values(customer_id=None))
        await run(delete(StaffSession).where(or_(StaffSession.customer_id == company_id, StaffSession.user_id.in_(people))))
        await run(delete(UserSource).where(UserSource.user_id.in_(people)))
        await run(delete(ChangeRecord).where(or_(ChangeRecord.company_id == company_id, ChangeRecord.conversation_id.in_(chats))))
        for model in (GeminiCall, ToolCallRecord, RunEvent, Message):
            await run(delete(model).where(model.conversation_id.in_(chats)))
        await run(delete(Draft).where(or_(Draft.company_id == company_id, Draft.conversation_id.in_(chats))))
        await run(delete(SkippedChat).where(SkippedChat.company_id == company_id))
        for model in (Approval, MemoryNote, Reminder, Notification):
            await run(delete(model).where(model.customer_id == company_id))
        numbers = select(TwilioConnection.id).where(TwilioConnection.company_id == company_id)
        await session.execute(delete(VoiceCall).where(VoiceCall.connection_id.in_(numbers)))
        for model in (SlackCard, SlackWorkspace, TeamsCard, TeamsTenant, TelegramChat, TelegramBot, WhatsAppChat, WhatsAppContact, WhatsAppNumber, SmsChat, TwilioConnection, SmsOptOut, LineChat, LineConnection, MetaChat, MetaPage, McpServer):
            await run(delete(model).where(model.company_id == company_id))
        await run(update(AgentRun).where(AgentRun.customer_id == company_id).values(parent_run_id=None))
        await run(delete(AgentRun).where(AgentRun.customer_id == company_id))
        await run(update(Conversation).where(Conversation.customer_id == company_id).values(
            parent_conversation_id=None, contact_id=None, contact_session_id=None
        ))
        await run(delete(Conversation).where(Conversation.customer_id == company_id))
        await run(delete(ContactSession).where(or_(ContactSession.contact_id.in_(contacts), ContactSession.widget_id.in_(widgets))))
        await run(delete(EmailLoginCode).where(EmailLoginCode.widget_id.in_(widgets)))
        for model in (Contact, Widget):
            await run(delete(model).where(model.company_id == company_id))
        for model in (
            CompanyRecord, KnowledgeChunk, UploadedItem, IndexedItem, SourceSync, SourceItem, SourceMap, SyncCost, ApprovalPolicy, Schedule,
            Job, StaffLoginToken, CompanyKey, CompanyApiConnection, User, CustomerAgent, CustomerSource, CustomerConnection, CustomerConfig,
        ):
            await run(delete(model).where(model.customer_id == company_id))
        await run(delete(Customer).where(Customer.id == company_id))
        await session.commit()
    except Exception:
        await session.rollback()
        raise
