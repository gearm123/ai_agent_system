"""The record of what was really written between the user and a match, as read from the dating app."""

from __future__ import annotations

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
