"""Long replies for chat apps that limit the length of one message."""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

MESSAGE_LIMIT = 4000
SEND_ATTEMPTS = 3


def split_message(text: str, limit: int = MESSAGE_LIMIT, in_bytes: bool = False) -> list[str]:
    """Parts no longer than the limit (characters, or UTF-8 bytes), cut at a line or a space where there is one."""
    rest = (text or "").strip()
    parts = []
    while len(rest.encode() if in_bytes else rest) > limit:
        # How many characters fit.
        fits = len(rest.encode()[:limit].decode(errors="ignore")) if in_bytes else limit
        cut = rest.rfind("\n", fits // 2, fits + 1)
        if cut < 0:
            cut = rest.rfind(" ", fits // 2, fits + 1)
        if cut < 0:
            cut = fits
        parts.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    if rest:
        parts.append(rest)
    return parts


async def send_parts(
    text: str, send_one: Callable[[str], Awaitable], error: type[Exception], *, limit: int = MESSAGE_LIMIT, in_bytes: bool = False
) -> None:
    """Send every part in order. A failed part is retried alone, so earlier parts are not repeated."""
    for part in split_message(text, limit, in_bytes):
        for attempt in range(1, SEND_ATTEMPTS + 1):
            try:
                await send_one(part)
                break
            except error:
                if attempt == SEND_ATTEMPTS:
                    raise
                await asyncio.sleep(attempt)
