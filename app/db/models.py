"""Shared tables. Every conversation, note, approval, run, and reminder belongs to one agent."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    false,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Agent(Base):
    """One row per agent. This is the configuration stored in the shared database."""

    __tablename__ = "agents"

    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    model: Mapped[str] = mapped_column(String(100))
    instructions: Mapped[str] = mapped_column(Text)
    tools: Mapped[list] = mapped_column(JSON)
    data_sources: Mapped[list] = mapped_column(JSON, default=list)
    max_steps: Mapped[int] = mapped_column(Integer)


class Customer(Base):
    """A company using the system. Its chats, notes, and approvals stay separate from every other company."""

    __tablename__ = "customers"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    monthly_limit_ils: Mapped[float | None] = mapped_column(Float, nullable=True)  # null: no AI usage limit
    topup_ils: Mapped[float | None] = mapped_column(Float, nullable=True)  # added to the limit in topup_month only
    topup_month: Mapped[str | None] = mapped_column(String(7), nullable=True)  # "2027-01"
    ai_model: Mapped[str] = mapped_column(String(80), default="gemini-2.5-flash", server_default="gemini-2.5-flash")
    usage_alerts: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # {"month": "2027-01", "levels": [60, 90]}


class CustomerAgent(Base):
    """The agents one company is allowed to use."""

    __tablename__ = "customer_agents"

    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    agent_name: Mapped[str] = mapped_column(ForeignKey("agents.name"), primary_key=True)


class CustomerSource(Base):
    """A data source that belongs to one company. Agents do not own sources."""

    __tablename__ = "customer_sources"

    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(50), primary_key=True)
    page_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)  # website only; null means the default


class CustomerConnection(Base):
    """OAuth login for one company and one platform. The refresh token never enters a prompt."""

    __tablename__ = "customer_connections"

    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    platform: Mapped[str] = mapped_column(String(40), primary_key=True)
    refresh_token: Mapped[str] = mapped_column(Text)
    scopes: Mapped[str] = mapped_column(Text, default="")
    account_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="active")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CustomerConfig(Base):
    """Non-secret company settings. Passwords and tokens live in secrets_enc."""

    __tablename__ = "customer_configs"

    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    description: Mapped[str] = mapped_column(Text, default="")
    website_url: Mapped[str] = mapped_column(Text, default="")
    timezone: Mapped[str] = mapped_column(String(64), default="")
    company_api_mode: Mapped[str] = mapped_column(String(20), default="mock")
    company_api_dataset: Mapped[str] = mapped_column(String(40), default="", server_default="")
    company_api_base_url: Mapped[str] = mapped_column(Text, default="")
    company_api_guide: Mapped[str] = mapped_column(Text, default="")
    company_api_auth: Mapped[str] = mapped_column(String(200), default="bearer")
    company_api_paths: Mapped[list | None] = mapped_column(JSON, nullable=True)
    write_policy: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    company_api_write_paths: Mapped[list | None] = mapped_column(JSON, nullable=True)
    company_api_catalogs: Mapped[list | None] = mapped_column(JSON, nullable=True)
    company_api_name: Mapped[str] = mapped_column(String(100), default="", server_default="")
    company_api_template: Mapped[str] = mapped_column(String(40), default="", server_default="")
    drive_folders_json: Mapped[str] = mapped_column(Text, default="{}")
    microsoft_folders_json: Mapped[str] = mapped_column(Text, default="{}", server_default="{}")
    drive_scope: Mapped[str] = mapped_column(String(20), default="selected")
    google_delegated_user: Mapped[str] = mapped_column(String(320), default="")
    imap_host: Mapped[str] = mapped_column(String(200), default="")
    imap_user: Mapped[str] = mapped_column(String(320), default="")
    smtp_host: Mapped[str] = mapped_column(String(200), default="")
    smtp_port: Mapped[int] = mapped_column(Integer, default=587)
    smtp_user: Mapped[str] = mapped_column(String(320), default="")
    smtp_from: Mapped[str] = mapped_column(String(320), default="")
    microsoft_tenant_id: Mapped[str] = mapped_column(String(100), default="")
    microsoft_client_id: Mapped[str] = mapped_column(String(100), default="")
    microsoft_user: Mapped[str] = mapped_column(String(320), default="")
    secrets_enc: Mapped[str] = mapped_column(Text, default="")
    branding: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    business_hours: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    custom_domains: Mapped[list | None] = mapped_column(JSON, nullable=True)
    embed_origins: Mapped[list | None] = mapped_column(JSON, nullable=True)
    embed_secret_enc: Mapped[str] = mapped_column(Text, default="")
    embed_agent: Mapped[str] = mapped_column(String(100), default="")
    dating_playbook: Mapped[str] = mapped_column(Text, default="", server_default="")
    extra_instructions: Mapped[str] = mapped_column(Text, default="", server_default="")
    onboarding: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # the wizard's progress
    lead_config: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # Leads: CRM push on/off and its request mapping


class Widget(Base):
    """A public chat placement for one company. The public key is safe to put on a website."""

    __tablename__ = "widgets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    public_key: Mapped[str] = mapped_column(String(80), unique=True)
    agent_name: Mapped[str] = mapped_column(ForeignKey("agents.name"))
    allowed_origins: Mapped[list] = mapped_column(JSON, default=list)
    branding: Mapped[dict] = mapped_column(JSON, default=dict)
    greeting: Mapped[str] = mapped_column(Text, default="")
    language: Mapped[str] = mapped_column(String(16), default="en")
    allow_guests: Mapped[bool] = mapped_column(Boolean, default=True)
    customer_signin: Mapped[bool] = mapped_column(Boolean, default=False)
    display_mode: Mapped[str] = mapped_column(String(16), default="bubble")
    auto_open: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_open_delay: Mapped[int] = mapped_column(Integer, default=5)
    teaser_text: Mapped[str] = mapped_column(String(120), default="")
    launcher_label: Mapped[str] = mapped_column(String(30), default="")
    handoff_mode: Mapped[str] = mapped_column(String(16), default="team")
    handoff_email: Mapped[str] = mapped_column(String(320), default="")
    handoff_whatsapp: Mapped[str] = mapped_column(String(40), default="")
    identity_secret_enc: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Contact(Base):
    """A customer of one company, either a guest or a verified person."""

    __tablename__ = "contacts"
    __table_args__ = (
        Index("ix_contacts_company_buyer", "company_id", "buyer_id"),
        Index("ix_contacts_company_email", "company_id", "email"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    buyer_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    is_guest: Mapped[bool] = mapped_column(Boolean, default=True)
    # A lead: set once the visitor agreed to be contacted. lead_at is the marker; lead_push is the CRM push result.
    phone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    lead_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lead_interest: Mapped[str] = mapped_column(Text, default="", server_default="")
    lead_summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    lead_conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lead_push: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContactSession(Base):
    """A browser session. Only the hash of the token is stored."""

    __tablename__ = "contact_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    contact_id: Mapped[str] = mapped_column(ForeignKey("contacts.id"), index=True)
    widget_id: Mapped[str] = mapped_column(ForeignKey("widgets.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EmailLoginCode(Base):
    """A one-time code for email sign-in. The code itself is stored hashed."""

    __tablename__ = "email_login_codes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    widget_id: Mapped[str] = mapped_column(ForeignKey("widgets.id"), index=True)
    email: Mapped[str] = mapped_column(String(320))
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CompanyKey(Base):
    """A key that identifies one user at one company. The raw key is not stored."""

    __tablename__ = "company_keys"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(200))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    prefix: Mapped[str] = mapped_column(String(12))
    personal: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserSource(Base):
    """Optional narrower list. When a user has any row, those are the only sources they may use."""

    __tablename__ = "user_sources"

    user_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    source: Mapped[str] = mapped_column(String(50), primary_key=True)


class User(Base):
    """A person at one company. Optional until permissions are turned on."""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(200), primary_key=True)
    customer_id: Mapped[str | None] = mapped_column(ForeignKey("customers.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(100))
    phone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True, index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    allowed_agents: Mapped[list] = mapped_column(JSON)
    # The company a platform admin last switched to, reopened at the next sign-in.
    last_company_id: Mapped[str | None] = mapped_column(String(100), nullable=True)


class McpServer(Base):
    """A remote MCP server a company's staff agents may use."""

    __tablename__ = "mcp_servers"
    __table_args__ = (UniqueConstraint("company_id", "name", name="uq_mcp_servers_company_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"))
    name: Mapped[str] = mapped_column(String(24))  # prefixes its tool names
    url: Mapped[str] = mapped_column(Text)
    auth_type: Mapped[str] = mapped_column(String(10), default="none")  # none, bearer, header
    header_name: Mapped[str] = mapped_column(String(100), default="")
    secret_enc: Mapped[str] = mapped_column(Text, default="")
    tools: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)  # None until listed once
    last_error: Mapped[str] = mapped_column(Text, default="")
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WebhookEndpoint(Base):
    """A company's outbound webhook address. The signing secret is stored encrypted."""

    __tablename__ = "webhook_endpoints"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    url: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    events: Mapped[list] = mapped_column(JSON, default=list)
    secret_enc: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WebhookDelivery(Base):
    """One event for one endpoint. The payload is kept only until it is delivered."""

    __tablename__ = "webhook_deliveries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)  # sent as X-Webhook-Id
    endpoint_id: Mapped[str] = mapped_column(ForeignKey("webhook_endpoints.id", ondelete="CASCADE"), index=True)
    event: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(10), default="pending")  # pending, success, failed
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")
    payload: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TelegramBot(Base):
    """A company's own Telegram bot. The widget gives its agent, greeting and handoff rules."""

    __tablename__ = "telegram_bots"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), unique=True)
    widget_id: Mapped[str] = mapped_column(ForeignKey("widgets.id"))
    token_enc: Mapped[str] = mapped_column(Text)
    webhook_secret_hash: Mapped[str] = mapped_column(String(64))
    bot_username: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TelegramChat(Base):
    """One private chat with a company's bot, and the conversation it is in now."""

    __tablename__ = "telegram_chats"
    __table_args__ = (UniqueConstraint("bot_id", "chat_id", name="uq_telegram_chats_bot_chat"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    bot_id: Mapped[str] = mapped_column(ForeignKey("telegram_bots.id"))
    chat_id: Mapped[str] = mapped_column(String(40))
    contact_id: Mapped[str] = mapped_column(ForeignKey("contacts.id"))
    contact_session_id: Mapped[str] = mapped_column(ForeignKey("contact_sessions.id"))
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SlackWorkspace(Base):
    """The Slack workspace a company installed the platform's app in. One company per workspace."""

    __tablename__ = "slack_workspaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), unique=True)
    team_id: Mapped[str] = mapped_column(String(32), unique=True)
    team_name: Mapped[str] = mapped_column(String(200), default="")
    bot_user_id: Mapped[str] = mapped_column(String(32), default="")
    bot_token_enc: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SlackCard(Base):
    """A Slack message with buttons for one approval or one changes message, so a decision can update it."""

    __tablename__ = "slack_cards"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    conversation_id: Mapped[str] = mapped_column(String(36))
    kind: Mapped[str] = mapped_column(String(10))  # approval, changes
    ref_id: Mapped[str] = mapped_column(String(36), unique=True)
    channel: Mapped[str] = mapped_column(String(32))
    ts: Mapped[str] = mapped_column(String(32))
    hebrew: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TeamsTenant(Base):
    """A company's Microsoft tenant for the platform's Teams bot. Without tenant_id, only a link code waits."""

    __tablename__ = "teams_tenants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), unique=True)
    tenant_id: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    service_url: Mapped[str] = mapped_column(String(300), default="")
    link_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    link_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TeamsCard(Base):
    """A Teams card with buttons for one approval or one changes message, so a decision can update it."""

    __tablename__ = "teams_cards"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    conversation_id: Mapped[str] = mapped_column(String(36))
    kind: Mapped[str] = mapped_column(String(10))  # approval, changes
    ref_id: Mapped[str] = mapped_column(String(36), unique=True)
    chat_id: Mapped[str] = mapped_column(String(500))
    activity_id: Mapped[str] = mapped_column(String(200))
    hebrew: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WhatsAppNumber(Base):
    """A company's WhatsApp Cloud API number. The widget gives its agent and handoff rules."""

    __tablename__ = "whatsapp_numbers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), unique=True)
    widget_id: Mapped[str] = mapped_column(ForeignKey("widgets.id"))
    phone_number_id: Mapped[str] = mapped_column(String(40), unique=True)
    waba_id: Mapped[str] = mapped_column(String(40))
    token_enc: Mapped[str] = mapped_column(Text)
    app_secret_enc: Mapped[str] = mapped_column(Text)
    verify_token_enc: Mapped[str] = mapped_column(Text)
    display_number: Mapped[str] = mapped_column(String(40), default="")
    coexistence: Mapped[bool] = mapped_column(Boolean, default=False)  # the number is also in the WhatsApp Business app
    answers: Mapped[bool] = mapped_column(Boolean, default=True)  # whether the agent answers on this number
    removed: Mapped[bool] = mapped_column(Boolean, default=False)  # the business unlinked us from the phone app
    rules: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # coexistence: when the agent answers
    sync: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # coexistence: the history and contacts request
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WhatsAppChat(Base):
    """One customer's chat with a company's number. bot_id is the number, named as in telegram_chats."""

    __tablename__ = "whatsapp_chats"
    __table_args__ = (UniqueConstraint("bot_id", "chat_id", name="uq_whatsapp_chats_bot_chat"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    bot_id: Mapped[str] = mapped_column(ForeignKey("whatsapp_numbers.id"))
    chat_id: Mapped[str] = mapped_column(String(40))
    contact_id: Mapped[str] = mapped_column(ForeignKey("contacts.id"))
    contact_session_id: Mapped[str] = mapped_column(ForeignKey("contact_sessions.id"))
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True)
    last_inbound_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WhatsAppContact(Base):
    """One phone on a number shared with the WhatsApp Business app. No message content from history is kept."""

    __tablename__ = "whatsapp_contacts"
    __table_args__ = (UniqueConstraint("bot_id", "phone", name="uq_whatsapp_contacts_bot_phone"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    bot_id: Mapped[str] = mapped_column(ForeignKey("whatsapp_numbers.id"))
    phone: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(200), default="")  # as saved in the owner's phone, for staff only
    known: Mapped[bool] = mapped_column(Boolean, default=False)  # from history or the saved contacts
    marked: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # set by staff, and wins over known
    agent_off: Mapped[bool] = mapped_column(Boolean, default=False)
    last_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    owner_replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TwilioConnection(Base):
    """A company's Twilio account and number. The widget gives the agent and handoff rules."""

    __tablename__ = "twilio_connections"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), unique=True)
    widget_id: Mapped[str] = mapped_column(ForeignKey("widgets.id"))
    account_sid: Mapped[str] = mapped_column(String(40))
    token_enc: Mapped[str] = mapped_column(Text)
    phone_number: Mapped[str] = mapped_column(String(20), unique=True)
    voice_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    voice_greeting: Mapped[str] = mapped_column(Text, default="", server_default="")
    voice_language: Mapped[str] = mapped_column(String(8), default="en", server_default="en")
    voice_name: Mapped[str] = mapped_column(String(40), default="Kore", server_default="Kore")
    voice_transfer_numbers: Mapped[list | None] = mapped_column(JSON, nullable=True)  # tried in order
    voice_hours: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # when a call may be transferred
    voice_ring_seconds: Mapped[int] = mapped_column(Integer, default=20, server_default="20")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class VoiceCall(Base):
    """One phone call: the one-time token of its media stream, and what its later callbacks need."""

    __tablename__ = "voice_calls"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    connection_id: Mapped[str] = mapped_column(ForeignKey("twilio_connections.id"), index=True)
    call_sid: Mapped[str] = mapped_column(String(64))
    caller: Mapped[str] = mapped_column(String(20))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    summary: Mapped[str] = mapped_column(Text, default="", server_default="")  # what the caller wants, for staff
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # the assistant left
    voicemail_url: Mapped[str | None] = mapped_column(Text, nullable=True)


class SmsChat(Base):
    """One phone number's thread with a company's number. bot_id is the connection, named as in telegram_chats."""

    __tablename__ = "sms_chats"
    __table_args__ = (UniqueConstraint("bot_id", "chat_id", name="uq_sms_chats_bot_chat"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    bot_id: Mapped[str] = mapped_column(ForeignKey("twilio_connections.id"))
    chat_id: Mapped[str] = mapped_column(String(40))
    contact_id: Mapped[str] = mapped_column(ForeignKey("contacts.id"))
    contact_session_id: Mapped[str] = mapped_column(ForeignKey("contact_sessions.id"))
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SmsOptOut(Base):
    """A number that sent STOP to a company. Nothing is texted to it until it sends START."""

    __tablename__ = "sms_opt_outs"
    __table_args__ = (UniqueConstraint("company_id", "phone", name="uq_sms_opt_outs_company_phone"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"))
    phone: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LineConnection(Base):
    """A company's LINE Messaging API channel. The widget gives the agent and handoff rules."""

    __tablename__ = "line_connections"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), unique=True)
    widget_id: Mapped[str] = mapped_column(ForeignKey("widgets.id"))
    channel_id: Mapped[str] = mapped_column(String(20))
    secret_enc: Mapped[str] = mapped_column(Text)
    token_enc: Mapped[str] = mapped_column(Text)
    bot_user_id: Mapped[str] = mapped_column(String(40), unique=True)  # the webhook's "destination"
    bot_name: Mapped[str] = mapped_column(String(100), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LineChat(Base):
    """One LINE user's thread with a company's account. bot_id is the connection, named as in telegram_chats."""

    __tablename__ = "line_chats"
    __table_args__ = (UniqueConstraint("bot_id", "chat_id", name="uq_line_chats_bot_chat"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    bot_id: Mapped[str] = mapped_column(ForeignKey("line_connections.id"))
    chat_id: Mapped[str] = mapped_column(String(40))
    contact_id: Mapped[str] = mapped_column(ForeignKey("contacts.id"))
    contact_session_id: Mapped[str] = mapped_column(ForeignKey("contact_sessions.id"))
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True)
    language: Mapped[str] = mapped_column(String(2), default="")
    unfollowed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MetaPage(Base):
    """A company's Facebook Page, and the Instagram account linked to it. The widget gives agent and handoff."""

    __tablename__ = "meta_pages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), unique=True)
    widget_id: Mapped[str] = mapped_column(ForeignKey("widgets.id"))
    page_id: Mapped[str] = mapped_column(String(40), unique=True)
    instagram_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    token_enc: Mapped[str] = mapped_column(Text)
    app_secret_enc: Mapped[str] = mapped_column(Text)
    verify_token_enc: Mapped[str] = mapped_column(Text)
    page_name: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MetaChat(Base):
    """One person's Messenger or Instagram chat with a company's Page. bot_id is the Page."""

    __tablename__ = "meta_chats"
    __table_args__ = (UniqueConstraint("bot_id", "channel", "chat_id", name="uq_meta_chats_bot_channel_chat"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    bot_id: Mapped[str] = mapped_column(ForeignKey("meta_pages.id"))
    channel: Mapped[str] = mapped_column(String(20))
    chat_id: Mapped[str] = mapped_column(String(40))
    contact_id: Mapped[str] = mapped_column(ForeignKey("contacts.id"))
    contact_session_id: Mapped[str] = mapped_column(ForeignKey("contact_sessions.id"))
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True)
    last_inbound_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_agent_user", "agent_name", "user_id"),
        Index("ix_conversations_handoff", "customer_id", "handled_by"),
        Index("ix_conversations_parent", "parent_conversation_id"),
        Index("uq_conversations_thread", "customer_id", "user_id", "thread_key", unique=True),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    agent_name: Mapped[str] = mapped_column(ForeignKey("agents.name"), index=True)
    user_id: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    trigger: Mapped[str] = mapped_column(String(20), default="chat")
    status: Mapped[str] = mapped_column(String(20), default="open")
    channel: Mapped[str] = mapped_column(String(20), default="web")
    channel_address: Mapped[str | None] = mapped_column(String(200), nullable=True)
    thread_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # What was really written on the dating app: [{"mine": bool, "text": str}], oldest first.
    match_thread: Mapped[list | None] = mapped_column(JSON, nullable=True)
    handled_by: Mapped[str] = mapped_column(String(20), default="agent")
    match_status: Mapped[str] = mapped_column(String(20), default="active", server_default="active")
    close_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    assigned_to: Mapped[str | None] = mapped_column(String(200), nullable=True)
    escalation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    escalation_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    # name and contact the visitor gave; follow_up lists it in the Inbox while the agent keeps the chat
    escalation_contact: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    parent_conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversations.id"), nullable=True
    )
    contact_id: Mapped[str | None] = mapped_column(ForeignKey("contacts.id"), nullable=True, index=True)
    contact_session_id: Mapped[str | None] = mapped_column(
        ForeignKey("contact_sessions.id"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AgentRun(Base):
    __tablename__ = "agent_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    agent_name: Mapped[str] = mapped_column(ForeignKey("agents.name"), index=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id"), index=True
    )
    parent_run_id: Mapped[str | None] = mapped_column(ForeignKey("agent_runs.id"), nullable=True, index=True)
    trigger: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(32), default="running", index=True)
    steps: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thinking_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cached_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    call_usage: Mapped[list | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    cost: Mapped[float | None] = mapped_column(Float, nullable=True)
    model_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stop_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "seq", name="uq_messages_conversation_seq"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("agent_runs.id"), nullable=True, index=True)
    seq: Mapped[int] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(String(20))
    type: Mapped[str] = mapped_column(String(32))
    content: Mapped[dict] = mapped_column(JSON)
    author_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    deciding_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # a changes decision is running


class Draft(Base):
    """A dating-coach message waiting for its user to approve it before the automation sends it."""

    __tablename__ = "drafts"
    __table_args__ = (Index("ix_drafts_owner_status", "company_id", "user_id", "status"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"))
    user_id: Mapped[str] = mapped_column(String(200))
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    thread_key: Mapped[str] = mapped_column(String(500))
    platform: Mapped[str] = mapped_column(String(200), default="")
    her_name: Mapped[str] = mapped_column(String(200), default="")
    her_last_messages: Mapped[str] = mapped_column(Text, default="")
    draft_text: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    # Why the automation could not send it, while the status is "not_sent" or "check".
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # How the coach read the moment (Genuine, Playful, Warm, Close or Calm), and why.
    mode: Mapped[str | None] = mapped_column(String(20), nullable=True)
    mode_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The text on screen when the user approved, and its SHA-256. The automation sends only a draft that still matches.
    approved_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    approved_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SkippedChat(Base):
    """A dating chat the automation saw and left alone, until its user adopts it as a match."""

    __tablename__ = "skipped_chats"
    __table_args__ = (UniqueConstraint("company_id", "user_id", "thread_key", name="uq_skipped_chats_thread"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"))
    user_id: Mapped[str] = mapped_column(String(200))
    thread_key: Mapped[str] = mapped_column(String(500))
    her_name: Mapped[str] = mapped_column(String(200), default="")
    reason: Mapped[str] = mapped_column(Text)
    # "skipped", then "adopt" once the user asks, then "adopted" once the automation has read the chat.
    status: Mapped[str] = mapped_column(String(20), default="skipped")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class MemoryNote(Base):
    __tablename__ = "memory_notes"
    __table_args__ = (Index("ix_memory_notes_agent_user", "agent_name", "user_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    agent_name: Mapped[str] = mapped_column(ForeignKey("agents.name"), index=True)
    user_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    content: Mapped[str] = mapped_column(Text)
    key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="agent")
    created_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Approval(Base):
    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    agent_name: Mapped[str] = mapped_column(ForeignKey("agents.name"), index=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    parent_conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversations.id"), nullable=True, index=True
    )
    run_id: Mapped[str | None] = mapped_column(ForeignKey("agent_runs.id"), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict] = mapped_column(JSON)
    summary: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ChangeRecord(Base):
    """One executed write, with what is needed to review or undo it."""

    __tablename__ = "change_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    company_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("agent_runs.id"), nullable=True, index=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    tool: Mapped[str] = mapped_column(String(100))
    method: Mapped[str | None] = mapped_column(String(10), nullable=True)
    path: Mapped[str] = mapped_column(Text, default="")  # API path, or the target of another tool
    request_body: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    before: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    after: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    reversible: Mapped[bool] = mapped_column(Boolean, default=False)
    revert_method: Mapped[str | None] = mapped_column(String(40), nullable=True)  # DELETE, or EXCEL_/WORD_ restore codes
    revert_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="applied")  # applied, accepted, reverted, revert_conflict
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class KnowledgeChunk(Base):
    """One piece of a company item, embedded ahead of time for search_knowledge."""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        Index("ix_knowledge_chunks_customer_source", "customer_id", "source"),
        UniqueConstraint("customer_id", "source", "item_id", "chunk_index", name="uq_knowledge_chunk"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    source: Mapped[str] = mapped_column(String(50))
    item_id: Mapped[str] = mapped_column(String(200))
    item_name: Mapped[str] = mapped_column(String(500))
    folder: Mapped[str | None] = mapped_column(String(100), nullable=True)
    owner_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    item_date: Mapped[str | None] = mapped_column(String(40), nullable=True)
    item_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    author: Mapped[str | None] = mapped_column(String(200), nullable=True)
    chunk_index: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UploadedItem(Base):
    """A file stored for one company. This is the uploads data source."""

    __tablename__ = "uploaded_items"
    __table_args__ = (Index("ix_uploaded_items_customer", "customer_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    name: Mapped[str] = mapped_column(String(500))
    item_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    parent: Mapped[str | None] = mapped_column(String(200), nullable=True)
    author: Mapped[str | None] = mapped_column(String(200), nullable=True)
    item_date: Mapped[str | None] = mapped_column(String(40), nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SourcePassage(Base):
    """A passage and its embedding, built before an agent asks a semantic question."""

    __tablename__ = "source_passages"
    __table_args__ = (Index("ix_source_passages_source", "source"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source: Mapped[str] = mapped_column(String(50))
    item_id: Mapped[str] = mapped_column(String(200))
    item_name: Mapped[str] = mapped_column(String(500))
    passage: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IndexedItem(Base):
    """Hash of an item already embedded, so sync can skip unchanged text."""

    __tablename__ = "indexed_items"

    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(50), primary_key=True)
    item_id: Mapped[str] = mapped_column(String(500), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CompanyRecord(Base):
    """The readable text of one record synced from a company API catalog."""

    __tablename__ = "company_records"

    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    item_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    path: Mapped[str] = mapped_column(String(200), default="")
    name: Mapped[str] = mapped_column(String(500), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SourceSync(Base):
    """Latest sync result for one company and one source.

    status is pending, running, ready, or failed. items is how many the
    source listed. processed and failed count catalog attempts.
    """

    __tablename__ = "source_syncs"

    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(50), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), default="idle")
    items: Mapped[int] = mapped_column(Integer, default=0)
    processed: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    chunks: Mapped[int] = mapped_column(Integer, default=0)
    removed: Mapped[int] = mapped_column(Integer, default=0)
    sitemap_pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delta_state: Mapped[str | None] = mapped_column(Text, nullable=True)  # OneDrive: delta links and what was synced


class SourceItem(Base):
    """Catalog entry for one file, message, or page in a company's source."""

    __tablename__ = "source_items"
    __table_args__ = (Index("ix_source_items_customer_source", "customer_id", "source"),)

    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(50), primary_key=True)
    item_id: Mapped[str] = mapped_column(String(500), primary_key=True)
    name: Mapped[str] = mapped_column(String(500), default="")
    path: Mapped[str] = mapped_column(String(500), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    doc_type: Mapped[str] = mapped_column(String(32), default="unknown")
    entities: Mapped[dict] = mapped_column(JSON, default=dict)
    key_dates: Mapped[dict] = mapped_column(JSON, default=dict)
    owner_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    item_date: Mapped[str | None] = mapped_column(String(40), nullable=True)
    mime_type: Mapped[str | None] = mapped_column(String(200), nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    text_chars: Mapped[int | None] = mapped_column(Integer, nullable=True)
    analysis_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    analysis_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SourceMap(Base):
    """Overview of one source: folders, common entities, and recent items."""

    __tablename__ = "source_maps"

    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(50), primary_key=True)
    body: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ApprovalPolicy(Base):
    """Which role may approve one action, and any extra conditions."""

    __tablename__ = "approval_policies"
    __table_args__ = (Index("ix_approval_policies_customer_action", "customer_id", "action"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    action: Mapped[str] = mapped_column(String(100))
    approver_role: Mapped[str] = mapped_column(String(100))
    conditions: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Schedule(Base):
    """A cron schedule the worker owns. One row is either an agent run or a job kind."""

    __tablename__ = "schedules"
    __table_args__ = (Index("ix_schedules_due", "enabled", "next_run_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    agent_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    job_kind: Mapped[str | None] = mapped_column(String(40), nullable=True)
    cron: Mapped[str] = mapped_column(String(100))
    timezone: Mapped[str] = mapped_column(String(64))
    task: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Job(Base):
    """One unit of work for the background worker. The web process only inserts rows."""

    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_status_run_after", "status", "run_after"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(40))
    customer_id: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Notification(Base):
    """One delivery attempt on one channel."""

    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_user", "customer_id", "user_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(200))
    conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    template: Mapped[str] = mapped_column(String(80))
    channel: Mapped[str] = mapped_column(String(20))
    body: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StaffSession(Base):
    """A signed-in staff browser. Only the hash of the session id is stored."""

    __tablename__ = "staff_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[str] = mapped_column(String(200), index=True)
    customer_id: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    platform_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    page_context: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    embedded: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StaffLoginToken(Base):
    """A single-use magic link, invite, or company-choice token. Stored hashed."""

    __tablename__ = "staff_login_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    purpose: Mapped[str] = mapped_column(String(20))
    email: Mapped[str] = mapped_column(String(320))
    customer_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    role: Mapped[str | None] = mapped_column(String(100), nullable=True)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Reminder(Base):
    __tablename__ = "reminders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    agent_name: Mapped[str] = mapped_column(ForeignKey("agents.name"), index=True)
    user_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    text: Mapped[str] = mapped_column(Text)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    recurrence: Mapped[str | None] = mapped_column(String(20), nullable=True)
    conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    run_task: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ModelPrice(Base):
    """Prices per million tokens for one model. Change a row to change later costs."""

    __tablename__ = "model_prices"

    model: Mapped[str] = mapped_column(String(80), primary_key=True)
    input_per_million: Mapped[float] = mapped_column(Float)
    cached_per_million: Mapped[float] = mapped_column(Float)
    output_per_million: Mapped[float] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SyncCost(Base):
    """One Gemini request made while syncing or indexing a source. Not part of the usage limit."""

    __tablename__ = "sync_costs"
    __table_args__ = (Index("ix_sync_costs_customer_started", "customer_id", "started_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(20))
    source: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(80))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thinking_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cached_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost: Mapped[float | None] = mapped_column(Float, nullable=True)


class PromptVersion(Base):
    """One version of shared rules, one agent's instructions, or one tool declaration."""

    __tablename__ = "prompt_versions"
    __table_args__ = (Index("ix_prompt_versions_kind_name", "kind", "name"),)

    content_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    body: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GeminiCall(Base):
    """One request to Gemini and the response metadata. The row is the review record."""

    __tablename__ = "gemini_calls"
    __table_args__ = (
        Index("ix_gemini_calls_run", "run_id", "call_number"),
        Index("ix_gemini_calls_conversation", "conversation_id"),
        Index("ix_gemini_calls_started", "started_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id"), index=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    call_number: Mapped[int] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    model: Mapped[str] = mapped_column(String(80))
    temperature: Mapped[float | None] = mapped_column(Float, nullable=True)
    thinking_budget: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tool_mode: Mapped[str] = mapped_column(String(80), default="automatic_function_calling_disabled")
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thinking_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cached_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    instructions_chars: Mapped[int] = mapped_column(Integer, default=0)
    person_chars: Mapped[int] = mapped_column(Integer, default=0)
    clock_chars: Mapped[int] = mapped_column(Integer, default=0)
    rules_chars: Mapped[int] = mapped_column(Integer, default=0)
    data_sources_chars: Mapped[int] = mapped_column(Integer, default=0)
    notes_chars: Mapped[int] = mapped_column(Integer, default=0)
    page_context_chars: Mapped[int] = mapped_column(Integer, default=0)
    history_messages: Mapped[int] = mapped_column(Integer, default=0)
    history_chars: Mapped[int] = mapped_column(Integer, default=0)
    compacted_results: Mapped[int] = mapped_column(Integer, default=0)
    full_results: Mapped[int] = mapped_column(Integer, default=0)
    compacted_history: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_names: Mapped[list] = mapped_column(JSON, default=list)
    rules_hash: Mapped[str] = mapped_column(String(64), default="")
    instructions_hash: Mapped[str] = mapped_column(String(64), default="")
    tool_hashes: Mapped[list] = mapped_column(JSON, default=list)
    note_ids: Mapped[list] = mapped_column(JSON, default=list)
    response_kind: Mapped[str] = mapped_column(String(32), default="empty")
    finish_reason: Mapped[str] = mapped_column(String(80), default="not returned")
    safety: Mapped[list] = mapped_column(JSON, default=list)
    system_note: Mapped[str] = mapped_column(Text, default="")
    trigger: Mapped[str | None] = mapped_column(String(40), nullable=True)
    cost: Mapped[float | None] = mapped_column(Float, nullable=True)
    request_body: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class ToolCallRecord(Base):
    """One tool execution, with the arguments and a structured result summary."""

    __tablename__ = "tool_calls"
    __table_args__ = (
        Index("ix_tool_calls_run", "run_id"),
        Index("ix_tool_calls_conversation", "conversation_id"),
        Index("ix_tool_calls_started", "started_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id"), index=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    gemini_call_number: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str] = mapped_column(String(120))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    arguments: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    result_chars: Mapped[int] = mapped_column(Integer, default=0)
    truncated_before_model: Mapped[bool] = mapped_column(Boolean, default=False)


class RunEvent(Base):
    """A runner decision, in the order it happened."""

    __tablename__ = "run_events"
    __table_args__ = (
        Index("ix_run_events_run", "run_id", "seq"),
        Index("ix_run_events_conversation", "conversation_id"),
        Index("ix_run_events_created", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id"), index=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(40))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CompanyApiConnection(Base):
    """An additional Company API of a company. The first one is in CustomerConfig. A removed row is kept so its
    tool name is never given to another system."""

    __tablename__ = "company_api_connections"
    __table_args__ = (UniqueConstraint("customer_id", "slug", name="uq_company_api_connections_slug"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"))
    slug: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(100))
    base_url: Mapped[str] = mapped_column(Text, default="")
    auth: Mapped[str] = mapped_column(String(200), default="bearer")
    token_enc: Mapped[str] = mapped_column(Text, default="")
    guide: Mapped[str] = mapped_column(Text, default="")
    paths: Mapped[list | None] = mapped_column(JSON, nullable=True)
    write_paths: Mapped[list | None] = mapped_column(JSON, nullable=True)
    catalogs: Mapped[list | None] = mapped_column(JSON, nullable=True)
    template: Mapped[str] = mapped_column(String(40), default="")
    kind: Mapped[str] = mapped_column(String(10), default="rest", server_default="rest")  # rest, graphql or sql
    query_fields: Mapped[list | None] = mapped_column(JSON, nullable=True)  # GraphQL: allowed query root fields
    mutation_fields: Mapped[list | None] = mapped_column(JSON, nullable=True)
    row_limit: Mapped[int] = mapped_column(Integer, default=200, server_default="200")  # SQL: rows per query
    removed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ClientAction(Base):
    """One thing a run asked the Office task pane to do. No foreign keys: it never blocks deleting a chat."""

    __tablename__ = "client_actions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    conversation_id: Mapped[str] = mapped_column(String(36), index=True)
    session_id: Mapped[str] = mapped_column(String(36))  # the pane session that may answer
    approval_id: Mapped[str | None] = mapped_column(String(36), nullable=True)  # an edit applied after approval
    tool: Mapped[str] = mapped_column(String(100))
    args: Mapped[dict] = mapped_column(JSON, default=dict)  # emptied once used: it can hold document text
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending, answered, expired
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
