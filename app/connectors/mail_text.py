"""Turn a raw mailbox body into the text a model should read."""

from __future__ import annotations

import html
import re

_IMAGE_NAME = re.compile(r"\.(?:gif|png|jpe?g|webp|bmp|ico|svg)$", re.IGNORECASE)
_IMAGE_MAGIC = re.compile(r"GIF8[79]a|\x89PNG|JFIF|data:image/", re.IGNORECASE)
_IMAGE_ATTACHMENT = re.compile(
    r"^Attachment:\s+\S+\.(?:gif|png|jpe?g|webp|bmp|ico|svg)\s*$",
    re.IGNORECASE,
)
_CID = re.compile(r"\[cid:[^\]]+\]|<cid:[^>]+>|cid:image\S*", re.IGNORECASE)
_TAG = re.compile(r"(?is)<(script|style)\b[^>]*>.*?</\1>|<[^>]+>")
_TRACKING = re.compile(
    r"<?https?://(?:"
    r"urldefense\.proofpoint\.com\S*|"
    r"\S*proofpointessentials\.com\S*|"
    r"\S*awstrack\.me\S*|"
    r"\S*safelinks\.protection\.outlook\.com\S*|"
    r"\S*[?&]utm_[^\s<>\"]+"
    r")>?",
    re.IGNORECASE,
)
_ON_WROTE = re.compile(r"^On .{0,300} wrote:\s*$", re.IGNORECASE)
_FORWARD = re.compile(r"^-{2,}\s*(?:Forwarded message|Original Message)\s*-*\s*$", re.IGNORECASE)
_FROM = re.compile(r"^From:\s+\S", re.IGNORECASE)
_META = re.compile(r"^(?:Sent|Date|To|Cc|Subject):\s+\S", re.IGNORECASE | re.MULTILINE)


def is_image_name(name: str) -> bool:
    return _IMAGE_NAME.search(name or "") is not None


def clean_email_body(text: str) -> tuple[str, int]:
    """Remove images, markup, tracking URLs, and quoted messages after the newest three.

    The integer is the length of the cleaned text.
    """
    raw = text or ""
    if "<" in raw and ">" in raw:
        raw = _TAG.sub(" ", raw)
        raw = html.unescape(raw)
    raw = _TRACKING.sub("", raw)
    raw = _CID.sub("", raw)
    raw = _drop_images(raw)
    kept = _latest_messages(raw, 3)
    cleaned = re.sub(r"\n{3,}", "\n\n", kept).strip()
    return cleaned, len(cleaned)


def present_email_text(body: str, attachments: list[tuple[str, str]] | None = None) -> tuple[str, int]:
    """Clean the body and any non-image attachment text, and return that length."""
    parts = [body or ""]
    for name, text in attachments or []:
        if is_image_name(name) or _IMAGE_MAGIC.search(text or ""):
            continue
        if text:
            parts.append(f"Attachment: {name}\n{text}")
    return clean_email_body("\n\n".join(part for part in parts if part))


def _drop_images(text: str) -> str:
    kept: list[str] = []
    skipping = False
    for line in text.splitlines():
        if _IMAGE_ATTACHMENT.match(line.strip()) or _IMAGE_MAGIC.search(line):
            skipping = True
            continue
        if skipping:
            if _readable(line):
                skipping = False
                kept.append(line)
            continue
        if _readable(line):
            kept.append(line)
    return "\n".join(kept)


def _readable(line: str) -> bool:
    if not line.strip():
        return True
    sample = line[:500]
    odd = sum(1 for char in sample if ord(char) < 32 and char != "\t")
    return odd < max(1, len(sample)) * 0.15


def _latest_messages(text: str, keep: int) -> str:
    lines = text.splitlines()
    starts = [0]
    for index, line in enumerate(lines):
        stripped = line.lstrip("> ").strip()
        if not stripped or index == 0:
            continue
        if _ON_WROTE.match(stripped) or _FORWARD.match(stripped):
            starts.append(index)
            continue
        if _FROM.match(stripped):
            window = "\n".join(item.lstrip("> ").strip() for item in lines[index : index + 6])
            if _META.search(window):
                starts.append(index)
    ordered = sorted(set(starts))
    parts: list[str] = []
    bounds = ordered + [len(lines)]
    for start, end in zip(bounds, bounds[1:]):
        chunk = "\n".join(lines[start:end]).strip()
        if chunk:
            parts.append(chunk)
    return "\n\n".join(parts[:keep])
