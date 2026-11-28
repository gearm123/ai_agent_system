"""Freeze the clock used when a system instruction is built."""

from __future__ import annotations

from datetime import datetime

from app.core.context_builder import _clock


FROZEN = datetime(2026, 3, 16, 9, 30)


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return FROZEN
        return FROZEN.replace(tzinfo=tz)


def frozen_label(timezone_name: str = "Asia/Jerusalem") -> str:
    import app.core.context_builder as builder

    original = builder.datetime
    builder.datetime = FrozenDateTime
    try:
        return _clock(timezone_name)
    finally:
        builder.datetime = original
