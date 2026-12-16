"""Runtime settings loaded from the environment."""

from __future__ import annotations

import json
from functools import lru_cache

from pydantic import PrivateAttr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_database_url(url: str) -> str:
    """Turn a Render or local database URL into an async SQLAlchemy URL.

    Render injects ``postgres://`` or ``postgresql://``. The app uses the
    psycopg v3 driver. Local development and tests use SQLite.
    """
    raw = (url or "").strip()
    if not raw:
        return "sqlite+aiosqlite:///./bot_system.db"
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://") :]
    if raw.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw[len("postgresql://") :]
    if raw.startswith("postgresql+psycopg://"):
        return raw
    if raw.startswith("sqlite+aiosqlite://"):
        return raw
    if raw.startswith("sqlite://"):
        return "sqlite+aiosqlite://" + raw[len("sqlite://") :]
    return raw


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gemini_api_key: str = ""
    gemini_backend: str = "api_key"  # or "vertex": application default credentials, no key
    gcp_project: str = ""
    gcp_location: str = ""
    dating_no_reply_days: int = 7  # a dating match she has not answered for this long is closed; 0 never
    run_migrations_on_start: bool = True  # false: `alembic` does nothing here, migrations run as their own step
    gemini_model: str = "gemini-2.5-flash"
    gemini_expansion_model: str = "gemini-3.5-flash-lite"
    gemini_summary_model: str = "gemini-3.5-flash-lite"
    gemini_folder_model: str = "gemini-3.5-flash-lite"
    gemini_extract_model: str = "gemini-2.5-flash"
    gemini_file_model: str = "gemini-2.5-flash"
    gemini_embedding_model: str = "gemini-embedding-001"
    embedding_dimensions: int = 768
    semantic_search_enabled: bool = True
    dating_coach_model: str = "gemini-2.5-flash"
    dating_company_id: str = "gil-personal"  # the one company the /dating app is for
    voice_model: str = "gemini-4-live"  # the Gemini Live model that answers phone calls
    voice_max_minutes: float = 10  # a call is ended politely at this length
    voice_max_concurrent: int = 3  # calls the assistant answers at once, per company; 0 or less means no cap
    default_company_model: str = "gemini-2.5-flash"  # the model a new company's agents use
    default_monthly_limit_ils: float = 30  # the AI usage limit a new company starts with; 0 or less means none
    ils_per_usd: float = 3.7  # converts the tracked USD cost to shekels
    model_prices_json: str = ""  # optional price overrides: {"model": {"input": 1, "cached": 0.1, "output": 5}} per million tokens
    database_url: str = "sqlite+aiosqlite:///./bot_system.db"
    api_key: str = ""
    # Rate limits read the caller's address from a proxy header only on Render, or when one is named here.
    render: bool = False  # Render sets RENDER=true
    client_ip_header: str = ""  # such as cf-connecting-ip; empty means x-forwarded-for on Render
    trusted_proxy_hops: int = 1  # which address from the end of that header
    encryption_key: str = ""
    knowledge_sync_minutes: int = 60
    worker_poll_seconds: float = 2
    worker_stale_seconds: int = 900
    sync_timeout_seconds: int = 3600  # one sync job's child process
    whatsapp_token: str = ""
    whatsapp_phone_id: str = ""
    company_whatsapp_token: str = ""  # these two are filled per company by the overlay, never from the server
    company_whatsapp_phone_id: str = ""
    telegram_bot_token: str = ""
    company_telegram_bot_token: str = ""  # filled per company by the overlay, never from the server
    timezone: str = "Asia/Jerusalem"
    company_name: str = "Demo Manufacturing Ltd"
    company_description: str = ""
    company_extra_instructions: str = ""
    company_contact_email: str = ""
    smtp_reply_to: str = ""
    _server: "Settings | None" = PrivateAttr(default=None)  # set on a company's copy
    company_website_url: str = ""
    company_api_mode: str = "mock"
    company_api_dataset: str = ""  # mock mode: "" is the manufacturing demo, or "sunset-realty"
    company_api_base_url: str = ""
    company_api_token: str = ""
    company_api_guide: str = ""
    company_api_auth: str = "bearer"
    company_api_paths: list[str] = []
    google_service_account_json: str = ""
    google_delegated_user: str = ""
    drive_folders_json: str = "{}"
    microsoft_folders_json: str = "{}"
    drive_scope: str = "selected"
    debug_prompts: bool = False
    log_full_prompts: bool = False
    review_log_days: int = 90
    full_prompt_days: int = 14
    imap_host: str = ""
    imap_user: str = ""
    imap_password: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    app_name: str = "Staff App"  # named in invitations when a company has no app name of its own
    backup_s3_endpoint: str = ""
    backup_s3_bucket: str = ""
    backup_s3_key_id: str = ""
    backup_s3_secret: str = ""
    microsoft_tenant_id: str = ""
    microsoft_client_id: str = ""
    microsoft_client_secret: str = ""
    microsoft_user: str = ""
    public_base_url: str = "http://127.0.0.1:8000"
    office_addin_id: str = "e437bcf9-cec0-4751-91b7-e4981da9af25"  # keep it: Office knows the add-in by this id
    platform_admin_emails: str = ""
    privacy_contact_email: str = ""  # shown on /privacy, /terms and /data-deletion
    app_origins: str = ""
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    microsoft_oauth_client_id: str = ""
    microsoft_oauth_client_secret: str = ""
    microsoft_oauth_tenant: str = "common"
    meta_app_id: str = ""  # the platform's own Meta app, for companies that do not bring theirs
    meta_app_secret: str = ""
    meta_webhook_verify_token: str = ""
    meta_login_config_id: str = ""  # optional: a Facebook Login for Business configuration, sent instead of the scopes
    meta_wa_signup_config_id: str = ""  # the Embedded Signup configuration: turns on "Connect WhatsApp"
    slack_client_id: str = ""  # the platform's own Slack app
    slack_client_secret: str = ""
    slack_signing_secret: str = ""
    teams_bot_app_id: str = ""  # the platform's own Azure Bot
    teams_bot_app_password: str = ""
    teams_bot_tenant_id: str = ""  # only for a single-tenant registration: where its token comes from
    max_agent_steps: int = 8
    history_message_limit: int = 40
    tool_result_max_chars: int = 12000
    tool_result_max_items: int = 50  # the longest list the model is shown from a company, connected or source tool
    tool_result_max_string: int = 1000  # the longest single text value in those results
    full_read_max_chars: int = 80000
    input_token_budget: int = 150000
    memory_note_limit: int = 30
    tool_timeout_seconds: float = 30
    invoice_amount_tolerance: float = 0.02

    @field_validator("database_url", mode="before")
    @classmethod
    def _blank_database_url(cls, value: object) -> object:
        if value is None or str(value).strip() == "":
            return "sqlite+aiosqlite:///./bot_system.db"
        return value

    @field_validator("voice_model", mode="before")
    @classmethod
    def _blank_voice_model(cls, value: object) -> object:
        return str(value or "").strip() or "gemini-4-live"

    @field_validator("voice_max_minutes", mode="before")
    @classmethod
    def _blank_voice_minutes(cls, value: object) -> object:
        return 10 if value is None or str(value).strip() == "" else value

    @field_validator("voice_max_concurrent", mode="before")
    @classmethod
    def _blank_voice_concurrent(cls, value: object) -> object:
        return 3 if value is None or str(value).strip() == "" else value

    @field_validator("gemini_backend", mode="before")
    @classmethod
    def _known_gemini_backend(cls, value: object) -> str:
        name = str(value or "").strip().lower() or "api_key"
        if name not in ("api_key", "vertex"):
            raise ValueError("GEMINI_BACKEND must be api_key or vertex.")
        return name

    @field_validator("default_monthly_limit_ils", mode="before")
    @classmethod
    def _blank_default_limit(cls, value: object) -> object:
        return 30 if value is None or str(value).strip() == "" else value

    @field_validator("ils_per_usd", mode="before")
    @classmethod
    def _blank_rate(cls, value: object) -> object:
        return 3.7 if value is None or str(value).strip() == "" else value

    @field_validator("run_migrations_on_start", mode="before")
    @classmethod
    def _blank_run_migrations(cls, value: object) -> object:
        return True if value is None or str(value).strip() == "" else value

    @property
    def gemini_configured(self) -> bool:
        if self.gemini_backend == "vertex":
            return bool(self.gcp_project.strip() and self.gcp_location.strip())
        return bool(self.gemini_api_key)

    @property
    def gemini_missing(self) -> str:
        if self.gemini_backend == "vertex":
            return "GCP_PROJECT and GCP_LOCATION are not configured"
        return "GEMINI_API_KEY is not configured"

    @property
    def sqlalchemy_url(self) -> str:
        return normalize_database_url(self.database_url)

    @property
    def drive_folders(self) -> dict[str, str]:
        raw = (self.drive_folders_json or "").strip() or "{}"
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(key): str(item) for key, item in data.items() if item}

    @property
    def microsoft_folders(self) -> dict[str, str]:
        """OneDrive and SharePoint folder limits: a name for each folder, as driveId:itemId, or an item id in the user's own OneDrive."""
        try:
            data = json.loads((self.microsoft_folders_json or "").strip() or "{}")
        except json.JSONDecodeError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(key): str(item) for key, item in data.items() if item}

    @property
    def drive_configured(self) -> bool:
        return bool(self.google_service_account_json.strip()) and bool(self.drive_folders)

    @property
    def imap_configured(self) -> bool:
        return bool(self.imap_host.strip() and self.imap_user.strip() and self.imap_password)

    @property
    def server(self) -> "Settings":
        """The server's own settings, also from a company's copy of them."""
        return self._server or self

    @property
    def smtp_configured(self) -> bool:
        return bool(self.smtp_host.strip() and self.smtp_from.strip())

    @property
    def google_delegated(self) -> bool:
        return bool(self.google_service_account_json.strip() and self.google_delegated_user.strip())

    @property
    def microsoft_configured(self) -> bool:
        return bool(
            self.microsoft_tenant_id.strip()
            and self.microsoft_client_id.strip()
            and self.microsoft_client_secret.strip()
            and self.microsoft_user.strip()
        )

    @property
    def google_oauth_configured(self) -> bool:
        return bool(self.google_oauth_client_id.strip() and self.google_oauth_client_secret.strip())

    @property
    def meta_app_configured(self) -> bool:
        return bool(self.meta_app_id.strip() and self.meta_app_secret.strip() and self.meta_webhook_verify_token.strip())

    @property
    def wa_signup_configured(self) -> bool:
        return self.meta_app_configured and bool(self.meta_wa_signup_config_id.strip())

    @property
    def teams_configured(self) -> bool:
        return bool(self.teams_bot_app_id.strip() and self.teams_bot_app_password.strip())

    @property
    def slack_configured(self) -> bool:
        return bool(self.slack_client_id.strip() and self.slack_client_secret.strip() and self.slack_signing_secret.strip())

    @property
    def microsoft_oauth_configured(self) -> bool:
        return bool(self.microsoft_oauth_client_id.strip() and self.microsoft_oauth_client_secret.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()
