"""Per-company settings and secrets. Server settings never fill a company's login."""

from __future__ import annotations

import json
import re
from contextvars import ContextVar
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.connectors.api_connections import load_connections
from app.db.models import Customer, CustomerConfig, CustomerConnection, MetaPage, TelegramBot, WhatsAppNumber, Widget
from app.security.crypto import decrypt_secrets, decrypt_text, encrypt_secrets, encrypt_text

current_company: ContextVar["CompanyCredentials | None"] = ContextVar("current_company", default=None)

SECRET_FIELDS = (
    "company_api_token",
    "google_service_account_json",
    "imap_password",
    "smtp_password",
    "microsoft_client_secret",
)


@dataclass
class CompanyCredentials:
    customer_id: str
    name: str = ""
    description: str = ""
    website_url: str = ""
    company_api_mode: str = "mock"
    company_api_dataset: str = ""
    company_api_base_url: str = ""
    company_api_token: str = ""
    company_api_guide: str = ""
    company_api_auth: str = "bearer"
    company_api_paths: list[str] = field(default_factory=list)
    drive_folders: dict[str, str] = field(default_factory=dict)
    microsoft_folders: dict[str, str] = field(default_factory=dict)
    drive_scope: str = "selected"
    google_service_account_json: str = ""
    google_delegated_user: str = ""
    google_refresh_token: str = ""
    imap_host: str = ""
    imap_user: str = ""
    imap_password: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    microsoft_tenant_id: str = ""
    microsoft_client_id: str = ""
    microsoft_client_secret: str = ""
    microsoft_user: str = ""
    microsoft_refresh_token: str = ""
    google_connection_status: str = "active"
    microsoft_connection_status: str = "active"
    pending_rotations: dict[str, str] = field(default_factory=dict)
    pending_reconnects: set[str] = field(default_factory=set)
    timezone: str = ""
    write_policy: dict = field(default_factory=dict)
    company_api_write_paths: list[dict] = field(default_factory=list)
    company_api_catalogs: list[dict] = field(default_factory=list)
    company_api_name: str = ""
    company_api_connections: list = field(default_factory=list)  # the additional ones, as ApiConnection
    extra_instructions: str = ""
    contact_email: str = ""
    telegram_bot_token: str = ""
    whatsapp_token: str = ""
    whatsapp_phone_id: str = ""
    meta_page_token: str = ""
    meta_page_id: str = ""

    def secret_flags(self) -> dict[str, bool]:
        return {
            "company_api_token": bool(self.company_api_token),
            "google_service_account_json": bool(self.google_service_account_json),
            "imap_password": bool(self.imap_password),
            "smtp_password": bool(self.smtp_password),
            "microsoft_client_secret": bool(self.microsoft_client_secret),
            "google_refresh_token": bool(self.google_refresh_token),
            "microsoft_refresh_token": bool(self.microsoft_refresh_token),
        }


def overlay(settings: Settings, company: CompanyCredentials) -> Settings:
    """A settings copy whose company fields come only from this company."""
    bound = settings.model_copy(
        update={
            "company_name": company.name,
            "company_description": company.description,
            "company_extra_instructions": company.extra_instructions,
            "company_contact_email": company.contact_email,
            "smtp_reply_to": "",
            "company_telegram_bot_token": company.telegram_bot_token,
            "company_whatsapp_token": company.whatsapp_token,
            "company_whatsapp_phone_id": company.whatsapp_phone_id,
            "company_website_url": company.website_url,
            "company_api_mode": company.company_api_mode or "mock",
            "company_api_dataset": company.company_api_dataset,
            "company_api_base_url": company.company_api_base_url,
            "company_api_token": company.company_api_token,
            "company_api_guide": company.company_api_guide,
            "company_api_auth": company.company_api_auth or "bearer",
            "company_api_paths": list(company.company_api_paths),
            "google_service_account_json": company.google_service_account_json,
            "google_delegated_user": company.google_delegated_user,
            "drive_folders_json": json.dumps(company.drive_folders),
            "microsoft_folders_json": json.dumps(company.microsoft_folders),
            "drive_scope": company.drive_scope or "selected",
            "imap_host": company.imap_host,
            "imap_user": company.imap_user,
            "imap_password": company.imap_password,
            "smtp_host": company.smtp_host,
            "smtp_port": company.smtp_port or 587,
            "smtp_user": company.smtp_user,
            "smtp_password": company.smtp_password,
            "smtp_from": company.smtp_from,
            "microsoft_tenant_id": company.microsoft_tenant_id,
            "microsoft_client_id": company.microsoft_client_id,
            "microsoft_client_secret": company.microsoft_client_secret,
            "microsoft_user": company.microsoft_user,
            **({"timezone": company.timezone} if company.timezone else {}),
        }
    )
    bound._server = settings.server
    return bound


async def _contact_email(session: AsyncSession, customer_id: str) -> str:
    """The notification address of the company's oldest active widget that has a usable one."""
    query = (
        select(Widget.handoff_email)
        .where(Widget.company_id == customer_id, Widget.active.is_(True))
        .order_by(Widget.created_at, Widget.id)
    )
    for value in (await session.execute(query)).scalars():
        address = (value or "").strip()
        if re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+", address):
            return address
    return ""


async def _telegram_token(session: AsyncSession, settings: Settings, customer_id: str) -> str:
    stored = await session.scalar(select(TelegramBot.token_enc).where(TelegramBot.company_id == customer_id))
    return _token(settings, stored or "")


async def _whatsapp(session: AsyncSession, settings: Settings, customer_id: str) -> dict[str, str]:
    row = await session.scalar(select(WhatsAppNumber).where(WhatsAppNumber.company_id == customer_id))
    if row is None:
        return {}
    return {"whatsapp_token": _token(settings, row.token_enc), "whatsapp_phone_id": row.phone_number_id}


async def _meta_page(session: AsyncSession, settings: Settings, customer_id: str) -> dict[str, str]:
    row = await session.scalar(select(MetaPage).where(MetaPage.company_id == customer_id))
    if row is None:
        return {}
    return {"meta_page_token": _token(settings, row.token_enc), "meta_page_id": row.page_id}


async def load_company(session: AsyncSession, settings: Settings, customer_id: str) -> CompanyCredentials:
    customer = await session.get(Customer, customer_id)
    config = await session.get(CustomerConfig, customer_id)
    secrets = decrypt_secrets(settings, config.secrets_enc) if config and config.secrets_enc else {}
    google = await session.get(CustomerConnection, (customer_id, "google"))
    microsoft = await session.get(CustomerConnection, (customer_id, "microsoft"))
    folders: dict[str, str] = {}
    if config and config.drive_folders_json:
        try:
            loaded = json.loads(config.drive_folders_json)
        except json.JSONDecodeError:
            loaded = {}
        if isinstance(loaded, dict):
            folders = {str(key): str(value) for key, value in loaded.items() if value}
    return CompanyCredentials(
        customer_id=customer_id,
        name=customer.name if customer else "",
        description=(config.description if config else "") or "",
        website_url=(config.website_url if config else "") or "",
        company_api_mode=(config.company_api_mode if config else "") or "mock",
        company_api_dataset=(config.company_api_dataset if config else "") or "",
        company_api_base_url=(config.company_api_base_url if config else "") or "",
        company_api_token=secrets.get("company_api_token", ""),
        company_api_guide=(config.company_api_guide if config else "") or "",
        company_api_auth=(config.company_api_auth if config else "") or "bearer",
        company_api_paths=[str(item) for item in ((config.company_api_paths if config else None) or [])],
        drive_folders=folders,
        microsoft_folders=_folder_map(config.microsoft_folders_json if config else ""),
        drive_scope=(config.drive_scope if config and config.drive_scope else "") or "selected",
        google_service_account_json=secrets.get("google_service_account_json", ""),
        google_delegated_user=(config.google_delegated_user if config else "") or "",
        google_refresh_token=_token(settings, google.refresh_token if google else ""),
        google_connection_status=(google.status if google else "") or "active",
        imap_host=(config.imap_host if config else "") or "",
        imap_user=(config.imap_user if config else "") or "",
        imap_password=secrets.get("imap_password", ""),
        smtp_host=(config.smtp_host if config else "") or "",
        smtp_port=(config.smtp_port if config else None) or 587,
        smtp_user=(config.smtp_user if config else "") or "",
        smtp_password=secrets.get("smtp_password", ""),
        smtp_from=(config.smtp_from if config else "") or "",
        microsoft_tenant_id=(config.microsoft_tenant_id if config else "") or "",
        microsoft_client_id=(config.microsoft_client_id if config else "") or "",
        microsoft_client_secret=secrets.get("microsoft_client_secret", ""),
        microsoft_user=(config.microsoft_user if config else "") or "",
        microsoft_refresh_token=_token(settings, microsoft.refresh_token if microsoft else ""),
        microsoft_connection_status=(microsoft.status if microsoft else "") or "active",
        timezone=(config.timezone if config else "") or "",
        write_policy=dict((config.write_policy if config else None) or {}),
        company_api_write_paths=list((config.company_api_write_paths if config else None) or []),
        company_api_catalogs=list((config.company_api_catalogs if config else None) or []),
        company_api_name=(config.company_api_name if config else "") or "",
        company_api_connections=await load_connections(session, settings, customer_id),
        extra_instructions=(config.extra_instructions if config else "") or "",
        contact_email=await _contact_email(session, customer_id),
        telegram_bot_token=await _telegram_token(session, settings, customer_id),
        **await _whatsapp(session, settings, customer_id),
        **await _meta_page(session, settings, customer_id),
    )


def google_refresh() -> str:
    company = current_company.get()
    if company is None or company.google_connection_status == "needs_reconnect":
        return ""
    return company.google_refresh_token or ""


def microsoft_refresh() -> str:
    company = current_company.get()
    if company is None or company.microsoft_connection_status == "needs_reconnect":
        return ""
    return company.microsoft_refresh_token or ""


def connection_needs_reconnect(platform: str) -> bool:
    company = current_company.get()
    if company is None:
        return False
    if platform == "google":
        return company.google_connection_status == "needs_reconnect"
    if platform == "microsoft":
        return company.microsoft_connection_status == "needs_reconnect"
    return False


def company_service_account() -> tuple[str, str]:
    """This company's service account and delegated user. Server settings are not a fallback."""
    company = current_company.get()
    if company is None:
        return "", ""
    return company.google_service_account_json or "", company.google_delegated_user or ""


def company_drive_folders() -> dict[str, str]:
    company = current_company.get()
    if company is None:
        return {}
    return dict(company.drive_folders)


def drive_folders_are_limited() -> bool:
    """True when this company named the Drive folders agents may use.

    A connected Drive with an empty map is cataloged from the account, and
    agents that have the Drive source can use that catalog. Named folders
    keep the per-agent allow list.
    """
    company = current_company.get()
    if company is None:
        return True
    return bool(company.drive_folders)


def company_microsoft_app() -> tuple[str, str, str, str]:
    """Tenant, client id, client secret, and mailbox for this company only."""
    company = current_company.get()
    if company is None:
        return "", "", "", ""
    return (
        company.microsoft_tenant_id or "",
        company.microsoft_client_id or "",
        company.microsoft_client_secret or "",
        company.microsoft_user or "",
    )


def note_rotated_refresh(platform: str, token: str) -> None:
    company = current_company.get()
    fresh = (token or "").strip()
    if company is None or not fresh:
        return
    if platform == "microsoft":
        if fresh == company.microsoft_refresh_token:
            return
        company.microsoft_refresh_token = fresh
        company.microsoft_connection_status = "active"
    elif platform == "google":
        if fresh == company.google_refresh_token:
            return
        company.google_refresh_token = fresh
        company.google_connection_status = "active"
    else:
        return
    company.pending_rotations[platform] = fresh


def note_reconnect(platform: str) -> None:
    company = current_company.get()
    if company is None or platform not in {"google", "microsoft"}:
        return
    if platform == "microsoft":
        if company.microsoft_connection_status == "needs_reconnect":
            return
        company.microsoft_connection_status = "needs_reconnect"
        company.microsoft_refresh_token = ""
    else:
        if company.google_connection_status == "needs_reconnect":
            return
        company.google_connection_status = "needs_reconnect"
        company.google_refresh_token = ""
    company.pending_reconnects.add(platform)


def seal_token(settings: Settings, token: str) -> str:
    return encrypt_text(settings, token) if token else ""


def _folder_map(raw: str | None) -> dict[str, str]:
    try:
        loaded = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return {str(key): str(item) for key, item in loaded.items() if item} if isinstance(loaded, dict) else {}


def _json_value(raw: str | None):
    try:
        return json.loads(raw or "{}")
    except Exception:
        return raw or ""


async def save_company_config(
    session: AsyncSession,
    settings: Settings,
    customer_id: str,
    values: dict,
    secrets: dict[str, str],
) -> CustomerConfig:
    row = await session.get(CustomerConfig, customer_id)
    previous_folders = row.drive_folders_json if row is not None else None
    previous_microsoft = row.microsoft_folders_json if row is not None else None
    if row is None:
        row = CustomerConfig(customer_id=customer_id)
        session.add(row)
    for key, value in values.items():
        if value is not None and hasattr(row, key):
            setattr(row, key, value)
    current = decrypt_secrets(settings, row.secrets_enc) if row.secrets_enc else {}
    for key, value in secrets.items():
        if value:
            current[key] = value
    row.secrets_enc = encrypt_secrets(settings, current)
    await session.commit()
    await session.refresh(row)
    new_folders = values.get("drive_folders_json")
    if new_folders is not None and _json_value(previous_folders) != _json_value(new_folders):
        from app.db.repositories import customer_source_names
        from app.knowledge.trigger import request_sync

        enabled = await customer_source_names(session, customer_id) or []
        if "drive" in enabled:
            await request_sync(session, customer_id, ["drive"])
    new_microsoft = values.get("microsoft_folders_json")
    if new_microsoft is not None and _json_value(previous_microsoft) != _json_value(new_microsoft):
        from app.db.repositories import customer_source_names
        from app.knowledge.trigger import request_sync

        if "onedrive" in (await customer_source_names(session, customer_id) or []):
            await request_sync(session, customer_id, ["onedrive"])
    return row


async def seed_local_from_server(session: AsyncSession, settings: Settings) -> None:
    """Copy this server's single-tenant settings onto company 'local' once."""
    customer = await session.get(Customer, "local")
    if customer is None:
        return
    existing = await session.get(CustomerConfig, "local")
    if existing is not None:
        return
    await save_company_config(
        session,
        settings,
        "local",
        {
            "description": settings.company_description,
            "website_url": settings.company_website_url,
            "company_api_mode": settings.company_api_mode or "mock",
            "company_api_base_url": settings.company_api_base_url,
            "company_api_guide": settings.company_api_guide,
            "company_api_auth": settings.company_api_auth or "bearer",
            "drive_folders_json": settings.drive_folders_json or "{}",
            "google_delegated_user": settings.google_delegated_user,
            "imap_host": settings.imap_host,
            "imap_user": settings.imap_user,
            "smtp_host": settings.smtp_host,
            "smtp_port": settings.smtp_port,
            "smtp_user": settings.smtp_user,
            "smtp_from": settings.smtp_from,
            "microsoft_tenant_id": settings.microsoft_tenant_id,
            "microsoft_client_id": settings.microsoft_client_id,
            "microsoft_user": settings.microsoft_user,
            "timezone": settings.timezone,
        },
        {
            "company_api_token": settings.company_api_token,
            "google_service_account_json": settings.google_service_account_json,
            "imap_password": settings.imap_password,
            "smtp_password": settings.smtp_password,
            "microsoft_client_secret": settings.microsoft_client_secret,
        },
    )


def _token(settings: Settings, stored: str) -> str:
    return decrypt_text(settings, stored) if stored else ""
