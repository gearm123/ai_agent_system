"""Make extracted content safe to store. Postgres refuses NUL bytes in text and JSON."""

from __future__ import annotations

import re

# C0 controls except tab, newline and carriage return, then DEL and lone surrogates.
_INVALID = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")


def clean_text(value: str) -> str:
    return _INVALID.sub("", value)


def clean(value):
    """Clean every string inside dicts, lists and tuples. Anything else, such as bytes, is kept."""
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, dict):
        return {clean(key): clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(clean(item) for item in value)
    return value
