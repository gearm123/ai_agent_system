"""Recover English typed while the Hebrew keyboard was active.

The stored text stays as the person typed it. The model also receives the
English keys when the Hebrew letters are not Hebrew words.
"""

from __future__ import annotations

_HEBREW_TO_ENGLISH = str.maketrans(
    "/'קראטוןםפ" + "שדגכעיחלךף," + "זסבהנמצתץ",
    "qwertyuiop" + "asdfghjkl;'" + "zxcvbnm,.",
)

_ENGLISH_WORDS = {
    "a", "an", "and", "are", "anything", "at", "be", "can", "calendar", "do", "drive",
    "email", "emails", "for", "from", "gmail", "have", "hello", "hi", "how", "i", "in",
    "is", "it", "last", "me", "meeting", "meetings", "most", "my", "no", "not", "now",
    "of", "on", "paycheck", "please", "recent", "schedule", "scheduled", "see", "soon",
    "that", "the", "this", "to", "today", "tomorrow", "what", "when", "where", "who",
    "why", "with", "yes", "you", "your", "file", "files",
}


def layout_note(text: str) -> str:
    converted = english_from_hebrew_layout(text)
    if not converted:
        return text
    return f"{text}\n(Typed with the Hebrew keyboard; English keys: {converted})"


def english_from_hebrew_layout(text: str) -> str | None:
    letters = [character for character in text if character.isalpha()]
    if len(letters) < 8:
        return None
    hebrew = sum(1 for character in letters if "\u0590" <= character <= "\u05ff")
    if hebrew / len(letters) < 0.6:
        return None
    converted = text.translate(_HEBREW_TO_ENGLISH)
    words = [word.strip(".,!?;:'\"").lower() for word in converted.split()]
    words = [word for word in words if word.isascii() and word.isalpha()]
    if len(words) < 2:
        return None
    known = sum(1 for word in words if word in _ENGLISH_WORDS)
    if known < 2 or known / len(words) < 0.4:
        return None
    return converted
