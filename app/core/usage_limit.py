"""Monthly AI usage limit per company.

Usage is the company's tracked Gemini cost this calendar month in Asia/Jerusalem, converted from USD to
shekels. It is one aggregate query. A company with no limit costs nothing extra on a run.
Warnings go out at 60% and 90% of limit plus top-up, once per month each. At 100% a new run does not start.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels.lead_mail import lead_mail_settings
from app.config import Settings
from app.db.models import AgentRun, Customer, GeminiCall, User
from app.notifications.service import notify
from app.staff.access import PLATFORM_ROLE

logger = logging.getLogger(__name__)

ZONE = ZoneInfo("Asia/Jerusalem")
WARN_LEVELS = (60, 90)
FULL = 100
TEMPLATE = "usage_notice"
RESET_EN = "The limit resets at the start of next month."
RESET_HE = "המכסה מתאפסת בתחילת החודש הבא."


@dataclass
class Usage:
    month: str
    limit: float | None  # shekels; None means no limit
    topup: float
    usage_ils: float
    usage_usd: float

    @property
    def enabled(self) -> bool:
        return self.limit is not None and self.limit + self.topup > 0

    @property
    def cap(self) -> float:
        return (self.limit or 0) + self.topup

    @property
    def percent(self) -> float:
        return self.usage_ils / self.cap * 100 if self.enabled else 0.0

    @property
    def blocked(self) -> bool:
        return self.enabled and self.percent >= FULL

    def as_dict(self) -> dict:
        return {
            "month": self.month,
            "monthly_limit_ils": self.limit,
            "topup_ils": self.topup,
            "usage_ils": round(self.usage_ils, 2),
            "percent": round(self.percent, 1) if self.enabled else None,
        }


def month_window(now: datetime | None = None) -> tuple[str, datetime, datetime]:
    """The calendar month in Asia/Jerusalem: its key, and its start and end as UTC times."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local = moment.astimezone(ZONE)
    start = datetime(local.year, local.month, 1, tzinfo=ZONE)
    end = datetime(local.year + (local.month == 12), local.month % 12 + 1, 1, tzinfo=ZONE)
    return f"{local.year}-{local.month:02d}", start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def clean_limit(value: float | None) -> float | None:
    """Empty, zero or negative means no limit."""
    return None if value is None or value <= 0 else round(float(value), 2)


def default_model(settings: Settings) -> str:
    """The model a new company starts with. An unpriced one in the env falls back to the standard."""
    from app.core.run_log import DEFAULT_MODEL, SELECTABLE_MODELS

    name = (settings.default_company_model or "").strip()
    return name if name in SELECTABLE_MODELS else DEFAULT_MODEL


def default_limit(settings: Settings) -> float | None:
    return clean_limit(settings.default_monthly_limit_ils)


async def month_usage_usd(session: AsyncSession, customer_id: str, start: datetime, end: datetime) -> float:
    """The company's Gemini cost this month across every agent and channel: one query."""
    total = await session.scalar(
        select(func.coalesce(func.sum(GeminiCall.cost), 0.0))
        .join(AgentRun, AgentRun.id == GeminiCall.run_id)
        .where(AgentRun.customer_id == customer_id, GeminiCall.started_at >= start, GeminiCall.started_at < end)
    )
    return float(total or 0)


async def current_usage(
    session: AsyncSession, settings: Settings, company: Customer, now: datetime | None = None
) -> Usage:
    month, start, end = month_window(now)
    topup = float(company.topup_ils or 0) if company.topup_month == month else 0.0
    limit = clean_limit(company.monthly_limit_ils)
    usd = await month_usage_usd(session, company.id, start, end) if limit is not None else 0.0
    return Usage(month, limit, topup, usd * settings.ils_per_usd, usd)


async def set_limits(
    session: AsyncSession,
    settings: Settings,
    company: Customer,
    *,
    limit: float | None,
    topup: float | None,
    now: datetime | None = None,
) -> Usage:
    """Save the limit and this month's top-up, then let warnings that no longer apply fire again later."""
    month = month_window(now)[0]
    company.monthly_limit_ils = clean_limit(limit)
    amount = max(0.0, float(topup or 0))
    company.topup_ils = round(amount, 2) if amount else None
    company.topup_month = month if amount else None
    await session.commit()
    return await evaluate(session, settings, company, now=now)


def _reached(percent: float) -> list[int]:
    return [level for level in (*WARN_LEVELS, FULL) if percent >= level]


async def evaluate(
    session: AsyncSession, settings: Settings, company: Customer, *, now: datetime | None = None, notify_people: bool = True
) -> Usage:
    """Current usage, with the warning that is due sent once. Call it before a run and after one."""
    usage = await current_usage(session, settings, company, now)
    if not usage.enabled:
        return usage
    alerts = company.usage_alerts or {}
    sent = set(alerts.get("levels") or []) if alerts.get("month") == usage.month else set()
    reached = set(_reached(usage.percent))
    kept = sent & reached  # a top-up that brings usage back under a level lets that warning fire again
    fresh = sorted(reached - kept)
    if alerts and (alerts.get("month") != usage.month or kept != sent):
        company.usage_alerts = {"month": usage.month, "levels": sorted(kept)}
        await session.commit()
    if not fresh or not notify_people:
        return usage
    company.usage_alerts = {"month": usage.month, "levels": sorted(kept | set(fresh))}
    await session.commit()  # marked first, so a second run at the same moment does not send it again
    try:
        await _send(session, settings, company, usage, fresh)
    except Exception:
        logger.exception("Could not send the usage notice for company %s", company.id)
    return usage


async def blocked(session: AsyncSession, settings: Settings, company_id: str) -> bool:
    """True when a new run must not start for this company."""
    company = await session.get(Customer, company_id)
    if company is None or clean_limit(company.monthly_limit_ils) is None:
        return False
    return (await evaluate(session, settings, company)).blocked


def _warning_text(company: Customer, percent: int) -> tuple[str, str]:
    subject = f"{company.name}: {percent}% of the monthly AI usage limit used"
    body = (
        f"{company.name}: {percent}% of this month's AI usage limit has been used. {RESET_EN}\n"
        f"{company.name}: נוצלו {percent}% ממכסת השימוש החודשית ב-AI. {RESET_HE}"
    )
    return subject, body


def _full_text(company: Customer) -> tuple[str, str]:
    subject = f"{company.name}: monthly AI usage limit reached"
    body = (
        f"{company.name}: the monthly AI usage limit has been reached (100%). The assistant will not start new runs. "
        f"{RESET_EN}\n"
        f"{company.name}: מכסת השימוש החודשית ב-AI הגיעה ל-100%. העוזר לא יתחיל ריצות חדשות. {RESET_HE}"
    )
    return subject, body


async def _people(session: AsyncSession, company_id: str) -> tuple[list[User], list[User]]:
    rows = (
        await session.execute(
            select(User).where(User.active.is_(True), ((User.role == PLATFORM_ROLE) | ((User.customer_id == company_id) & (User.role == "admin"))))
        )
    ).scalars().all()
    return [u for u in rows if u.role == PLATFORM_ROLE], [u for u in rows if u.role != PLATFORM_ROLE]


async def _send(session: AsyncSession, settings: Settings, company: Customer, usage: Usage, fresh: list[int]) -> None:
    platform, admins = await _people(session, company.id)
    can_mail = lead_mail_settings(settings) is not None
    warn = max((level for level in fresh if level in WARN_LEVELS), default=None)  # past both: only the 90% one
    notices: list[tuple[str, str, list[User], bool]] = []
    if warn is not None:
        subject, body = _warning_text(company, int(usage.percent) if usage.percent < FULL else warn)
        notices.append((subject, body, platform + admins, True))
    if FULL in fresh:
        subject, body = _full_text(company)
        notices.append((subject, body, platform, True))
    for subject, body, people, mail in notices:
        for user in people:
            channels = ["in_app"]
            data = {"text": body, "subject": subject}
            address = (user.email or "").strip()
            if mail and user.role == PLATFORM_ROLE and can_mail and "@" in address:
                channels.append("email")
                data["email"] = address
            await notify(session, user.id, TEMPLATE, data, channels, customer_id=company.id)


# What a run that does not start tells the person who asked.
STAFF_BLOCKED_EN = "The monthly AI usage limit for this company has been reached, so I can't start new requests. Please contact the platform admin."
STAFF_BLOCKED_HE = "מכסת השימוש החודשית ב-AI של החברה הסתיימה, ולכן לא ניתן להתחיל בקשות חדשות. יש לפנות למנהל הפלטפורמה."
VISITOR_BLOCKED_EN = "Sorry, the assistant is unavailable right now. Please leave your email or phone number here, or write to us{contact}, and our team will get back to you."
VISITOR_BLOCKED_HE = "מצטערים, העוזר אינו זמין כרגע. אפשר להשאיר כאן אימייל או מספר טלפון, או לכתוב לנו{contact}, והצוות שלנו יחזור אליכם."


def _hebrew(text: str) -> bool:
    return any("֐" <= char <= "׿" for char in text or "")


def blocked_reply(text: str, *, visitor: bool, contact_email: str = "") -> str:
    """The reply for a message that arrived at the limit, in the language it was written in."""
    hebrew = _hebrew(text)
    if not visitor:
        return STAFF_BLOCKED_HE if hebrew else STAFF_BLOCKED_EN
    contact = (contact_email or "").strip()
    template = VISITOR_BLOCKED_HE if hebrew else VISITOR_BLOCKED_EN
    return template.format(contact=f" ({contact})" if contact else "")
