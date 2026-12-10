"""Passing a phone call to a person: business hours, the TwiML that dials staff or takes a voicemail,
and what is written down about the outcome."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from xml.sax.saxutils import escape, quoteattr
from zoneinfo import ZoneInfo

from app.channels import twilio

PATH = "/public/twilio/voice"
WHISPER_PATH = PATH + "/whisper"
DIALED_PATH = PATH + "/dialed"
OFFER_PATH = PATH + "/voicemail"
RECORDED_PATH = PATH + "/recorded"
RECORDING_PATH = PATH + "/recording"
VOICEMAIL_SECONDS = 120
DEFAULT_RING_SECONDS = 20
DEFAULT_HOURS = {"days": [0, 1, 2, 3, 4], "from": "09:00", "to": "17:00", "timezone": "Asia/Jerusalem"}  # 0 is Sunday
_TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")

SAY = {
    "en": 'language="en-US"',
    "he": 'language="he-IL" voice="Google.he-IL-Standard-A"',
}
TEXT = {
    "en": {
        "whisper": "Call from a customer, about: {summary}",
        "offer": "No one is available right now. To leave a message, press 1. Otherwise you can hang up.",
        "record": "Please leave your message after the tone.",
        "thanks": "Thank you. Our team will get back to you. Goodbye.",
        "bye": "Goodbye.",
    },
    "he": {
        "whisper": "שיחה מלקוח, בנושא: {summary}",
        "offer": "אין כרגע נציג פנוי. להשארת הודעה הקישו 1. אחרת אפשר לנתק.",
        "record": "אנא השאירו הודעה לאחר הצפצוף.",
        "thanks": "תודה. הצוות שלנו יחזור אליכם. להתראות.",
        "bye": "להתראות.",
    },
}


def hours_of(value: dict | None) -> dict:
    return {**DEFAULT_HOURS, **(value or {})}


def hours_problem(value: dict) -> str:
    days = value.get("days")
    if not isinstance(days, list) or any(day not in range(7) for day in days):
        return "Days must be numbers from 0 (Sunday) to 6."
    if not all(_TIME.fullmatch(str(value.get(key) or "")) for key in ("from", "to")):
        return "Times must be written as HH:MM."
    try:
        ZoneInfo(str(value.get("timezone") or ""))
    except Exception:
        return "Unknown time zone."
    return ""


def within_hours(value: dict | None, now: datetime | None = None) -> bool:
    """A range that ends before it starts runs over midnight. Equal times mean the whole day."""
    hours = hours_of(value)
    local = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(hours["timezone"]))
    if (local.weekday() + 1) % 7 not in hours["days"]:
        return False
    at, start, end = local.strftime("%H:%M"), hours["from"], hours["to"]
    if start < end:
        return start <= at < end
    return start == end or at >= start or at < end


def say(language: str, key: str, **values) -> str:
    language = language if language in TEXT else "en"
    return f"<Say {SAY[language]}>{escape(TEXT[language][key].format(**values), {chr(39): '&apos;'})}</Say>"


def link(base: str, path: str, call_id: str, **extra) -> str:
    query = "".join(f"&{key}={value}" for key, value in extra.items())
    return f"{base.rstrip('/')}{path}?c={call_id}{query}"


def dial(base: str, call_id: str, numbers: list[str], index: int, caller_id: str, ring: int) -> str:
    """Ring one staff number. Twilio then asks DIALED_PATH what to do, which tries the next one."""
    action = link(base, DIALED_PATH, call_id, i=index)
    return (
        f'<Dial callerId={quoteattr(caller_id)} timeout="{int(ring)}" action={quoteattr(action)} method="POST">'
        f"<Number url={quoteattr(link(base, WHISPER_PATH, call_id))}>{escape(numbers[index])}</Number></Dial>"
    )


def offer(base: str, call_id: str, language: str) -> str:
    action = quoteattr(link(base, OFFER_PATH, call_id))
    return (
        f'<Gather input="dtmf" numDigits="1" timeout="8" action={action} method="POST">{say(language, "offer")}</Gather>'
        f'{say(language, "bye")}<Hangup/>'
    )


def record(base: str, call_id: str, language: str) -> str:
    return (
        f"{say(language, 'record')}"
        f'<Record maxLength="{VOICEMAIL_SECONDS}" playBeep="true" action={quoteattr(link(base, RECORDED_PATH, call_id))} '
        f'recordingStatusCallback={quoteattr(link(base, RECORDING_PATH, call_id))} method="POST"/>'
        f'{say(language, "bye")}<Hangup/>'
    )


async def redirect(account_sid: str, token: str, call_sid: str, inner: str) -> None:
    """Replace what the live call is doing with this TwiML. The media stream ends."""
    await twilio.call(account_sid, token, "POST", f"Calls/{call_sid}.json", {"Twiml": f"<Response>{inner}</Response>"})
