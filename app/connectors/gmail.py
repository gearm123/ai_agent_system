"""Gmail API. Calls are synchronous; tools run them in a thread."""

from __future__ import annotations

import base64
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr, getaddresses
from typing import Any
from zoneinfo import ZoneInfo

from app.config import Settings
from app.connectors.attachment_limits import ATTACHMENT_CHARS, ATTACHMENT_COUNT
from app.companies import company_service_account, connection_needs_reconnect, google_refresh
from app.connectors.google_workspace import GoogleNotConfigured, delegated_service, user_service
from app.connectors.mail_text import clean_email_body

GMAIL_SCOPE = ["https://www.googleapis.com/auth/gmail.readonly"]
GMAIL_SEND_SCOPE = ["https://www.googleapis.com/auth/gmail.send"]
GMAIL_COMPOSE_SCOPE = ["https://www.googleapis.com/auth/gmail.compose"]


class GmailClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._service = None

    def close(self) -> None:
        if self._service is not None:
            self._service.close()
            self._service = None

    def configured(self) -> bool:
        if google_refresh():
            return True
        raw, user = company_service_account()
        if raw.strip() and user.strip():
            return True
        return connection_needs_reconnect("google")

    def search(
        self,
        query: str,
        author: str | None,
        date_from: str | None,
        date_to: str | None,
        label: str | None,
        limit: int,
        page_token: str | None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        built = gmail_query(query, author, date_from, date_to, label, self.settings.timezone)
        kwargs: dict[str, Any] = {
            "userId": "me",
            "maxResults": max(1, min(limit, 50)),
        }
        if built:
            kwargs["q"] = built
        if page_token:
            kwargs["pageToken"] = page_token
        response = self._api().users().messages().list(**kwargs).execute()
        rows = []
        for item in response.get("messages") or []:
            rows.append(self._summary(item["id"]))
        return rows, response.get("nextPageToken")

    def count(
        self,
        query: str,
        author: str | None,
        date_from: str | None,
        date_to: str | None,
        label: str | None,
    ) -> int:
        """How many messages match. Only ids are listed, up to 10,000."""
        kwargs: dict[str, Any] = {"userId": "me", "maxResults": 500}
        built = gmail_query(query, author, date_from, date_to, label, self.settings.timezone)
        if built:
            kwargs["q"] = built
        total = 0
        for _ in range(20):
            response = self._api().users().messages().list(**kwargs).execute()
            total += len(response.get("messages") or [])
            if not response.get("nextPageToken"):
                break
            kwargs["pageToken"] = response["nextPageToken"]
        return total

    def read(self, message_id: str) -> dict[str, Any]:
        message = self._api().users().messages().get(userId="me", id=message_id, format="full").execute()
        return _present(message)

    def send(self, *, to: str, subject: str, body: str, cc: str | None = None) -> dict[str, Any]:
        """Send as the connected Gmail account. Requires the gmail.send scope on that login."""
        raw = _raw(to, subject, body, cc)
        self._send_api().users().messages().send(userId="me", body={"raw": raw}).execute()
        return {"status": "sent", "to": to, "subject": subject}

    def create_draft(self, to: str, subject: str, body: str, cc: str | None = None) -> dict[str, Any]:
        drafts = self._build(GMAIL_COMPOSE_SCOPE).users().drafts()
        created = drafts.create(userId="me", body={"message": {"raw": _raw(to, subject, body, cc)}}).execute()
        return {"status": "draft_saved", "draft_id": created.get("id"), "to": to, "subject": subject}

    def reply(self, message_id: str, body: str, reply_all: bool = False) -> dict[str, Any]:
        """Answer in the same thread. Reply-all copies everyone on the message except this account."""
        original = self._api().users().messages().get(
            userId="me", id=message_id, format="metadata",
            metadataHeaders=["From", "Reply-To", "To", "Cc", "Subject", "Message-ID", "References"],
        ).execute()
        headers = {item["name"].lower(): item["value"] for item in original.get("payload", {}).get("headers") or []}
        me = str(self._api().users().getProfile(userId="me").execute().get("emailAddress") or "").lower()
        sender = headers.get("reply-to") or headers.get("from", "")
        mine = any(address.lower() == me for _name, address in getaddresses([sender]))
        seen = {me}

        def people(*values: str) -> str:
            found = []
            for name, address in getaddresses([value for value in values if value]):
                if address and address.lower() not in seen:
                    seen.add(address.lower())
                    found.append(formataddr((name, address)))
            return ", ".join(found)

        # Answering your own message goes to the people you wrote to.
        to = people(headers.get("to", "")) if mine else people(sender)
        cc = people("" if mine else headers.get("to", ""), headers.get("cc", "")) if reply_all else ""
        if not to:
            raise RuntimeError("That message has nobody to reply to.")
        subject = headers.get("subject", "")
        if not subject.lower().startswith("re:"):
            subject = f"Re: {subject}"
        parent = headers.get("message-id", "")
        thread = {"In-Reply-To": parent, "References": f"{headers.get('references', '')} {parent}".strip()} if parent else {}
        sent = {"raw": _raw(to, subject, body, cc, thread), "threadId": original.get("threadId")}
        self._send_api().users().messages().send(userId="me", body=sent).execute()
        return {"status": "sent", "message_id": message_id, "reply_all": reply_all, "to": to, "cc": cc}

    def attachment_text(self, message_id: str, attachment_id: str, name: str = "") -> str:
        """The readable text of one attachment: pdf, docx, xlsx, csv and plain text. Anything else is empty."""
        from app.connectors.file_text import attachment_body_text

        loaded = (
            self._api()
            .users()
            .messages()
            .attachments()
            .get(userId="me", messageId=message_id, id=attachment_id)
            .execute()
        )
        data = base64.urlsafe_b64decode((loaded.get("data") or "") + "==")
        return attachment_body_text(name, "", data)

    def attachment_texts(self, message_id: str, attachments: list[dict[str, str]], max_count: int = ATTACHMENT_COUNT) -> list[tuple[str, str]]:
        """Name and text of the readable attachments of one message, for the sync."""
        found: list[tuple[str, str]] = []
        for item in attachments:
            if len(found) >= max_count:
                break
            try:
                text = self.attachment_text(message_id, item["id"], item.get("name") or "")
            except Exception:
                continue
            if text.strip():
                found.append((str(item.get("name") or ""), text[:ATTACHMENT_CHARS]))
        return found

    def _summary(self, message_id: str) -> dict[str, Any]:
        message = (
            self._api()
            .users()
            .messages()
            .get(userId="me", id=message_id, format="metadata", metadataHeaders=["From", "Subject", "Date"])
            .execute()
        )
        headers = {item["name"].lower(): item["value"] for item in message.get("payload", {}).get("headers") or []}
        names = _attachment_names(message.get("payload") or {})
        return {
            "id": message_id,
            "from": headers.get("from", ""),
            "subject": headers.get("subject", ""),
            "date": headers.get("date", ""),
            "snippet": (message.get("snippet") or "").strip(),
            "has_attachments": bool(names),
            "attachment_names": names,
        }

    def _api(self):
        if self._service is None:
            self._service = self._build(GMAIL_SCOPE)
        return self._service

    def _send_api(self):
        return self._build(GMAIL_SEND_SCOPE)

    def _build(self, scopes: list[str]):
        if connection_needs_reconnect("google") and not google_refresh():
            raise GoogleNotConfigured("Google needs to be reconnected.")
        token = google_refresh()
        if token:
            return user_service(self.settings, token, scopes, "gmail", "v1")
        return delegated_service(self.settings, scopes, "gmail", "v1")


def _raw(to: str, subject: str, body: str, cc: str | None = None, headers: dict[str, str] | None = None) -> str:
    message = EmailMessage()
    message["To"] = to
    message["Subject"] = subject
    if cc:
        message["Cc"] = cc
    for name, value in (headers or {}).items():
        message[name] = value
    message.set_content(body)
    return base64.urlsafe_b64encode(message.as_bytes()).decode()


def _attachment_names(payload: dict[str, Any]) -> list[str]:
    names: list[str] = []

    def walk(part: dict[str, Any]) -> None:
        filename = str(part.get("filename") or "").strip()
        if filename and filename not in names:
            names.append(filename)
        for child in part.get("parts") or []:
            if isinstance(child, dict):
                walk(child)

    if isinstance(payload, dict):
        walk(payload)
    return names


def _present(message: dict[str, Any]) -> dict[str, Any]:
    payload = message.get("payload") or {}
    headers = {item["name"].lower(): item["value"] for item in payload.get("headers") or []}
    texts: list[str] = []
    html_parts: list[str] = []
    attachments: list[dict[str, str]] = []
    _walk(payload, texts, html_parts, attachments)
    raw = "\n".join(texts) if texts else "\n".join(html_parts)
    body, cleaned_characters = clean_email_body(raw)
    return {
        "id": message.get("id"),
        "from": headers.get("from", ""),
        "subject": headers.get("subject", ""),
        "date": headers.get("date", ""),
        "snippet": (message.get("snippet") or "").strip(),
        "body": body,
        "cleaned_characters": cleaned_characters,
        "attachments": attachments,
        "has_attachments": bool(attachments),
        "attachment_names": [item["name"] for item in attachments],
    }


def _walk(
    part: dict[str, Any],
    texts: list[str],
    html_parts: list[str],
    attachments: list[dict[str, str]],
) -> None:
    filename = part.get("filename") or ""
    body = part.get("body") or {}
    if filename and body.get("attachmentId"):
        attachments.append({"id": body["attachmentId"], "name": filename})
    elif part.get("mimeType") == "text/plain" and body.get("data"):
        texts.append(base64.urlsafe_b64decode(body["data"] + "==").decode("utf-8", errors="replace"))
    elif part.get("mimeType") == "text/html" and body.get("data"):
        html_parts.append(base64.urlsafe_b64decode(body["data"] + "==").decode("utf-8", errors="replace"))
    for child in part.get("parts") or []:
        _walk(child, texts, html_parts, attachments)


def gmail_query(
    query: str | None,
    author: str | None,
    date_from: str | None,
    date_to: str | None,
    label: str | None,
    timezone: str | None = None,
) -> str:
    """Gmail q syntax. The sender and dates are separate from the keyword words.

    With a timezone, dates become Unix seconds for midnight there. Gmail reads a bare date as Pacific midnight.
    """
    parts = [query.strip()] if query and query.strip() else []
    sender = (author or "").strip()
    if sender.lower().startswith("from:"):
        parts.append(sender)
    elif sender:
        cleaned = sender.replace('"', "")
        parts.append(f'from:"{cleaned}"' if any(character.isspace() for character in cleaned) else f"from:{cleaned}")
    if date_from:
        parts.append("after:" + (_midnight(date_from, timezone) if timezone else date_from.replace("-", "/")))
    if date_to:
        following = _next_day(date_to[:10].replace("/", "-"))
        parts.append("before:" + (_midnight(following, timezone) if timezone else following.replace("-", "/")))
    if label:
        parts.append(f"label:{label}")
    return " ".join(parts)


def _midnight(iso: str, timezone: str) -> str:
    """Unix seconds at the start of that day in the timezone."""
    day = date.fromisoformat(iso[:10].replace("/", "-"))
    return str(int(datetime(day.year, day.month, day.day, tzinfo=ZoneInfo(timezone.strip())).timestamp()))


def _next_day(iso: str) -> str:
    year, month, day = (int(part) for part in iso.split("-"))
    return (date(year, month, day) + timedelta(days=1)).isoformat()


__all__ = ["GmailClient", "GoogleNotConfigured", "gmail_query"]
