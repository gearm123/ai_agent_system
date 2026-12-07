"""Caps for mail attachment text, shared by Outlook and Gmail."""

ATTACHMENT_BYTES = 15 * 1024 * 1024  # larger attachments are not read
ATTACHMENT_CHARS = 100_000  # text kept per attachment in the sync
ATTACHMENT_COUNT = 5  # attachments read per message in the sync
