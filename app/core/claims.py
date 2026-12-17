"""What the dating coach may say about her: profile facts, and the check that a draft states no others."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# The answer when the coach could not write a message that stays inside her profile. Clients show it as a failure.
COULDNT = "⚠ Coach couldn't write from her profile, open it fully and tap Another"

_LABELS = {
    "match", "bio", "about", "me", "my", "stage", "new", "no", "messages", "message", "yet", "empty", "age", "on",
    "bumble", "tinder", "okcupid", "hinge", "profile", "page", "her", "chat", "and", "the", "is", "none", "blank",
    "thread", "platform", "years", "old", "sync", "synced",
}


def has_profile_facts(text: str, name: str = "") -> bool:
    """True when the text says something about her beyond a name, an age, an empty bio and the stage."""
    cleaned = text or ""
    cleaned = re.sub(r"(?im)^\s*(thread|platform)\s*:.*$", " ", cleaned)
    cleaned = re.sub(r"https?://\S+|\b\S+\.com\S*", " ", cleaned)
    cleaned = re.sub(r"(?i)\bstage\s*:[^.\n]*", " ", cleaned)
    cleaned = re.sub(r"(?i)\b(bio|self-summary)\b[^.\n]{0,12}\b(empty|none|blank)\b", " ", cleaned)
    cleaned = re.sub(r"(?i)\bmatch\s+[^,:.\n]{1,40}", " ", cleaned)
    cleaned = re.sub(r"(?m)^\s*[^,\n]{1,40},\s*\d{2}\s*$", " ", cleaned)  # "Liza, 27": the top line of a profile
    for part in re.findall(r"\w+", name or ""):
        cleaned = re.sub(rf"(?i)\b{re.escape(part)}\b", " ", cleaned)
    words = [word for word in re.findall(r"[^\W\d_]{2,}", cleaned) if word.lower() not in _LABELS]
    return len(words) >= 3


def sources_text(*, profile: str, card: str, record: list[dict], question: str = "") -> str:
    """Everything the coach may know about her, as one text."""
    parts = []
    if profile.strip():
        parts.append(f"Her profile text:\n{profile.strip()}")
    if card.strip():
        parts.append(f"Her match card:\n{card.strip()}")
    if question.strip():
        parts.append(f"Her opening question:\n{question.strip()}")
    if record:
        lines = [f"{'Me' if m.get('mine') else 'Her'}: {' '.join(str(m.get('text', '')).split())}" for m in record]
        parts.append("The chat so far:\n" + "\n".join(lines))
    return "\n\n".join(parts) or "(nothing is known about her)"


def facts_from_text(text: str) -> list[str]:
    """The unsupported facts in the checker's answer: a JSON object or array. Anything unreadable is none."""
    cleaned = (text or "").strip()
    cleaned = re.sub(r"^```(?:json)?|```$", "", cleaned, flags=re.M).strip()
    try:
        data: Any = json.loads(cleaned)
    except ValueError:
        return []
    if isinstance(data, dict):
        data = data.get("unsupported", [])
    if not isinstance(data, list):
        return []
    return [str(item).strip()[:120] for item in data if str(item).strip()][:5]


async def unsupported_facts(gemini, draft: str, sources: str) -> tuple[list[str], str]:
    """(facts the draft states about her that the sources do not, outcome).

    The outcome is "clean", "unsupported", "skipped" (no checker) or "error". A failing checker never blocks a draft.
    """
    check = getattr(gemini, "check_claims", None)
    if check is None:
        return [], "skipped"
    try:
        response = await check(draft, sources)
    except Exception as exc:  # the check is a guard, not a dependency
        logger.warning("Fact check failed: %s", exc)
        return [], "error"
    facts = facts_from_text(getattr(response, "text", None) or "")
    return facts, "unsupported" if facts else "clean"
