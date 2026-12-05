"""The record of what was really written between the user and a match, as read from the dating app."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

RECORD_LIMIT = 19_000


def _key(message: dict) -> tuple[bool, str]:
    return bool(message["mine"]), " ".join(message["text"].split())


def merge(stored: list[dict], seen: list[dict]) -> list[dict]:
    """Add what the page shows to the record without duplicates, matching by text and order.

    The page may hold only part of the chat, so nothing already stored is dropped.
    """
    matcher = SequenceMatcher(a=[_key(m) for m in stored], b=[_key(m) for m in seen], autojunk=False)
    result: list[dict] = []
    for tag, start, end, seen_start, seen_end in matcher.get_opcodes():
        result.extend(stored[start:end])
        if tag != "equal":
            result.extend(seen[seen_start:seen_end])
    return result


def stamp(record: list[dict]) -> list[dict]:
    """Date each message by when it was first recorded."""
    now = datetime.now(timezone.utc).isoformat()
    return [message if message.get("at") else {**message, "at": now} for message in record]


def rebuild(stored: list[dict], seen: list[dict]) -> list[dict]:
    """The record exactly as the page shows it, keeping the dates of messages already known."""
    result = [dict(message) for message in seen]
    matcher = SequenceMatcher(a=[_key(m) for m in stored], b=[_key(m) for m in seen], autojunk=False)
    for block in matcher.get_matching_blocks():
        for offset in range(block.size):
            at = stored[block.a + offset].get("at")
            if at:
                result[block.b + offset]["at"] = at
    return stamp(result)


def unanswered(record: list[dict], days: int) -> bool:
    """True when the user wrote last and she has not answered for this many days. 0 days turns this off."""
    if days <= 0 or not record or not record[-1]["mine"] or not record[-1].get("at"):
        return False
    return datetime.now(timezone.utc) - datetime.fromisoformat(record[-1]["at"]) >= timedelta(days=days)


def briefing(record: list[dict]) -> str:
    """The record and what to write next, as part of the coach's request."""
    if not record:
        return "The chat on the app has no messages yet: this is a new match."
    lines = [f"{'Me' if m['mine'] else 'Her'}: {' '.join(m['text'].split())}" for m in record]
    while len(lines) > 1 and len("\n".join(lines)) > RECORD_LIMIT:
        lines.pop(0)
    last = (
        "He wrote last and she has not answered. Do not write an opener or repeat his message."
        if record[-1]["mine"]
        else "Her latest message is unanswered: write his reply to it. Do not write an opener."
    )
    return (
        "Conversation record from the app, oldest first (Me = the user, Her = the match). It is the truth about "
        "what was sent; your earlier suggestions in this chat may never have been sent. Learn his voice from his lines.\n"
        + "\n".join(lines)[-RECORD_LIMIT:]
        + f"\n\n{last}"
    )
