"""IMAP read and SMTP send. Both are blocking and run in a thread."""

from __future__ import annotations

import email
import imaplib
import smtplib
from datetime import date, timedelta
from email.message import EmailMessage
from email.header import decode_header
from typing import Any

from app.config import Settings

SMTP_TIMEOUT_SECONDS = 15  # for connecting and for each send step


class MailNotConfigured(RuntimeError):
    pass


class MailClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def search_messages(
        self,
        folder: str,
        query: str,
        sender: str | None,
        date: str | None,
        max_results: int,
        date_to: str | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        self._require_imap()
        criteria: list[str] = []
        if query:
            criteria.extend(["TEXT", _imap_atom(query)])
        if sender:
            criteria.extend(["FROM", _imap_atom(sender)])
        if date:
            criteria.extend(["SINCE", _imap_date(date)])
        if date_to:
            criteria.extend(["BEFORE", _imap_date(_next_iso_day(date_to))])
        if not criteria:
            criteria = ["ALL"]
        with self._imap() as client:
            client.select(folder)
            status, data = client.search(None, *criteria)
            if status != "OK":
                raise RuntimeError("IMAP search failed.")
            ids = data[0].split() if data and data[0] else []
            ordered = list(reversed(ids))
            start = max(0, offset)
            chosen = ordered[start : start + max_results]
            return [self._summary(client, item) for item in chosen]

    def list_messages(self, folder: str, unread_only: bool, max_results: int) -> list[dict[str, Any]]:
        self._require_imap()
        with self._imap() as client:
            client.select(folder)
            criteria = "UNSEEN" if unread_only else "ALL"
            status, data = client.search(None, criteria)
            if status != "OK":
                raise RuntimeError("IMAP search failed.")
            ids = data[0].split() if data and data[0] else []
            chosen = ids[-max_results:]
            rows = []
            for item in reversed(chosen):
                rows.append(self._summary(client, item))
            return rows

    def read_message(self, message_id: str) -> dict[str, Any]:
        self._require_imap()
        with self._imap() as client:
            client.select("INBOX")
            status, data = client.fetch(message_id.encode(), "(RFC822)")
            if status != "OK" or not data or not isinstance(data[0], tuple):
                raise RuntimeError("Message not found.")
            parsed = email.message_from_bytes(data[0][1])
            return _present(parsed, message_id)

    def attachment_text(self, message_id: str, attachment_name: str) -> dict[str, Any]:
        self._require_imap()
        with self._imap() as client:
            client.select("INBOX")
            status, data = client.fetch(message_id.encode(), "(RFC822)")
            if status != "OK" or not data or not isinstance(data[0], tuple):
                raise RuntimeError("Message not found.")
            parsed = email.message_from_bytes(data[0][1])
            for part in parsed.walk():
                name = part.get_filename()
                if name and _header(name) == attachment_name:
                    payload = part.get_payload(decode=True) or b""
                    charset = part.get_content_charset() or "utf-8"
                    try:
                        text = payload.decode(charset, errors="replace")
                    except LookupError:
                        text = payload.decode("utf-8", errors="replace")
                    return {"name": attachment_name, "text": text[:20000]}
        return {"error": f"Attachment '{attachment_name}' was not found."}

    def send(self, *, to: str, subject: str, body: str, cc: str | None, html: str | None = None) -> dict[str, Any]:
        if not self.settings.smtp_configured:
            raise MailNotConfigured("Email sending is not configured")
        message = EmailMessage()
        message["From"] = self.settings.smtp_from
        message["To"] = to
        message["Subject"] = subject
        if self.settings.smtp_reply_to:
            message["Reply-To"] = self.settings.smtp_reply_to
        if cc:
            message["Cc"] = cc
        message.set_content(body)
        if html:
            message.add_alternative(html, subtype="html")
        with smtplib.SMTP(self.settings.smtp_host, self.settings.smtp_port, timeout=SMTP_TIMEOUT_SECONDS) as client:
            client.starttls()
            if self.settings.smtp_user:
                client.login(self.settings.smtp_user, self.settings.smtp_password)
            client.send_message(message)
        return {"status": "sent", "to": to, "subject": subject}

    def _require_imap(self) -> None:
        if not self.settings.imap_configured:
            raise MailNotConfigured("Email is not configured")

    def _imap(self) -> imaplib.IMAP4_SSL:
        client = imaplib.IMAP4_SSL(self.settings.imap_host)
        client.login(self.settings.imap_user, self.settings.imap_password)
        return client

    def _summary(self, client: imaplib.IMAP4_SSL, item: bytes) -> dict[str, Any]:
        status, data = client.fetch(item, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
        header = b""
        if status == "OK" and data and isinstance(data[0], tuple):
            header = data[0][1]
        parsed = email.message_from_bytes(header)
        return {
            "id": item.decode(),
            "from": _header(parsed.get("From")),
            "subject": _header(parsed.get("Subject")),
            "date": _header(parsed.get("Date")),
        }


def _imap_date(iso: str) -> str:
    year, month, day = iso.split("-")
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return f"{int(day):02d}-{months[int(month) - 1]}-{year}"


def _next_iso_day(iso: str) -> str:
    year, month, day = (int(part) for part in iso.split("-"))
    return (date(year, month, day) + timedelta(days=1)).isoformat()


def _imap_atom(value: str) -> str:
    cleaned = value.replace("\\", "\\\\").replace('"', "")
    return f'"{cleaned}"'


def _header(value: str | None) -> str:
    if not value:
        return ""
    pieces = []
    for text, charset in decode_header(value):
        if isinstance(text, bytes):
            pieces.append(text.decode(charset or "utf-8", errors="replace"))
        else:
            pieces.append(text)
    return "".join(pieces)


def _present(parsed: email.message.Message, message_id: str) -> dict[str, Any]:
    from app.connectors.mail_text import clean_email_body

    body = ""
    html_body = ""
    attachments: list[str] = []
    if parsed.is_multipart():
        for part in parsed.walk():
            disposition = (part.get("Content-Disposition") or "").lower()
            if part.get_filename():
                attachments.append(_header(part.get_filename()))
                continue
            if "attachment" in disposition:
                continue
            if part.get_content_type() == "text/plain" and not body:
                body = _decode_part(part)
            elif part.get_content_type() == "text/html" and not html_body:
                html_body = _decode_part(part)
    else:
        body = _decode_part(parsed)
    cleaned, cleaned_characters = clean_email_body(body or html_body)
    return {
        "id": message_id,
        "from": _header(parsed.get("From")),
        "to": _header(parsed.get("To")),
        "subject": _header(parsed.get("Subject")),
        "date": _header(parsed.get("Date")),
        "body": cleaned,
        "cleaned_characters": cleaned_characters,
        "attachments": attachments,
    }


def _decode_part(part: email.message.Message) -> str:
    payload = part.get_payload(decode=True) or b""
    charset = part.get_content_charset() or "utf-8"
    return payload.decode(charset, errors="replace")
