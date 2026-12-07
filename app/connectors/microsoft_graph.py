"""Microsoft Graph for Outlook mail and Outlook calendar. Calls are synchronous."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from urllib.parse import quote

import httpx

from app.companies import (
    company_microsoft_app,
    connection_needs_reconnect,
    microsoft_refresh,
    note_reconnect,
    note_rotated_refresh,
)
from app.config import Settings

GRAPH = "https://graph.microsoft.com/v1.0"
from app.connectors.attachment_limits import ATTACHMENT_BYTES, ATTACHMENT_CHARS, ATTACHMENT_COUNT  # noqa: E402


class GraphNotConfigured(RuntimeError):
    pass


class GraphClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._token = ""

    def configured(self) -> bool:
        if connection_needs_reconnect("microsoft"):
            return True
        if microsoft_refresh() and self.settings.microsoft_oauth_configured:
            return True
        tenant, client_id, secret, user = company_microsoft_app()
        return bool(tenant.strip() and client_id.strip() and secret.strip() and user.strip())

    def messages(
        self,
        query: str,
        author: str | None,
        date_from: str | None,
        date_to: str | None,
        limit: int,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """One page of mail and the cursor for the next page, None on the last page."""
        if _next_link(cursor):
            response = self._get_url(str(cursor), search="search" in str(cursor).lower())
        else:
            terms = [query] if query else []
            if author:
                terms.append(f"from:{author}")
            if date_from:
                terms.append(f"received>={date_from}")
            if date_to:
                terms.append(f"received<={date_to}")
            user = self._principal()
            if terms:
                response = self._get(
                    f"{user}/messages",
                    {"$search": '"' + " ".join(terms) + '"', "$top": str(limit)},
                    search=True,
                )
            else:
                response = self._get(
                    f"{user}/messages",
                    {"$top": str(limit), "$orderby": "receivedDateTime desc"},
                )
        rows = response.get("value") or []
        return [_mail(item) for item in rows], _next_link(response.get("@odata.nextLink"))

    def read_message(self, message_id: str) -> dict[str, Any]:
        user = self._principal()
        item = self._get(f"{user}/messages/{message_id}")
        attachments = self._get(f"{user}/messages/{message_id}/attachments").get("value") or []
        presented = _mail(item)
        presented["attachments"] = [
            {"id": row.get("id"), "name": row.get("name")}
            for row in attachments
            if row.get("name")
        ]
        return presented

    def attachment_text(self, message_id: str, attachment_id: str) -> str:
        """The readable text of one attachment: pdf, docx, xlsx, csv and plain text. Anything else is empty."""
        user = self._principal()
        item = self._get(f"{user}/messages/{message_id}/attachments/{attachment_id}")
        return _attachment_text(item)

    def attachment_texts(self, message_id: str, max_count: int = ATTACHMENT_COUNT) -> list[tuple[str, str]]:
        """Name and text of the readable attachments of one message, for the sync."""
        user = self._principal()
        rows = self._get(f"{user}/messages/{message_id}/attachments").get("value") or []
        found: list[tuple[str, str]] = []
        for row in rows:
            if len(found) >= max_count:
                break
            if row.get("isInline"):
                continue
            try:
                text = _attachment_text(row)
            except Exception:
                continue
            if text.strip():
                found.append((str(row.get("name") or ""), text[:ATTACHMENT_CHARS]))
        return found

    def events(
        self,
        query: str,
        date_from: str | None,
        date_to: str | None,
        limit: int,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """One page of events by start time and the cursor for the next page, None on the last page."""
        if _next_link(cursor):
            response = self._get_url(str(cursor))
        else:
            start, end = _window(date_from, date_to)
            user = self._principal()
            response = self._get(
                f"{user}/calendarView",
                {"startDateTime": start, "endDateTime": end, "$top": str(limit), "$orderby": "start/dateTime"},
            )
        rows = [_event(item) for item in response.get("value") or []]
        if query:
            needle = query.lower()
            rows = [row for row in rows if needle in row["text"].lower() or needle in row["name"].lower()]
        return rows, _next_link(response.get("@odata.nextLink"))

    def read_event(self, event_id: str) -> dict[str, Any]:
        user = self._principal()
        return _event(self._get(f"{user}/events/{event_id}"))

    # Writes. Each is one request with no retry, so an approved action cannot run twice.

    def send_mail(self, to: str, subject: str, body: str, cc: str | None = None) -> dict[str, Any]:
        message = _outgoing(to, subject, body, cc)
        self._write("POST", f"{self._principal()}/sendMail", {"message": message, "saveToSentItems": True})
        return {"status": "sent", "to": to, "subject": subject}

    def reply_mail(self, message_id: str, body: str, reply_all: bool = False) -> dict[str, Any]:
        action = "replyAll" if reply_all else "reply"
        self._write("POST", f"{self._principal()}/messages/{quote(message_id, safe='')}/{action}", {"comment": body})
        return {"status": "sent", "message_id": message_id, "reply_all": reply_all}

    def create_draft(self, to: str, subject: str, body: str, cc: str | None = None) -> dict[str, Any]:
        created = self._write("POST", f"{self._principal()}/messages", _outgoing(to, subject, body, cc))
        return {"status": "draft_saved", "draft_id": created.get("id"), "to": to, "subject": subject}

    def create_event(self, fields: dict[str, Any]) -> dict[str, Any]:
        created = self._write("POST", f"{self._principal()}/events", _event_body(fields))
        return {"status": "created", "event_id": created.get("id"), "subject": fields.get("subject")}

    def update_event(self, event_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        self._write("PATCH", f"{self._principal()}/events/{quote(event_id, safe='')}", _event_body(fields))
        return {"status": "updated", "event_id": event_id}

    def cancel_event(self, event_id: str, comment: str = "") -> dict[str, Any]:
        self._write("POST", f"{self._principal()}/events/{quote(event_id, safe='')}/cancel", {"comment": comment})
        return {"status": "cancelled", "event_id": event_id}

    def _write(self, method: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        if not self.configured():
            raise GraphNotConfigured("Microsoft 365 is not configured.")
        headers = {"Authorization": "Bearer " + self._access_token()}
        response = httpx.request(method, GRAPH + path, json=body, headers=headers, timeout=60)
        if response.status_code >= 400:
            raise RuntimeError(f"Microsoft Graph returned {response.status_code}")
        return response.json() if response.content else {}

    def _get(self, path: str, params: dict | None = None, search: bool = False) -> dict[str, Any]:
        return self._request(GRAPH + path, params, search)

    def _get_url(self, url: str, search: bool = False) -> dict[str, Any]:
        """A next-page link that Graph gave us. Nothing else is fetched."""
        if not _next_link(url):
            raise RuntimeError("That page cursor is not valid.")
        return self._request(url, None, search)

    def _request(self, url: str, params: dict | None, search: bool) -> dict[str, Any]:
        if not self.configured():
            raise GraphNotConfigured("Microsoft 365 is not configured.")
        headers = {"Authorization": "Bearer " + self._access_token()}
        if search:
            headers["ConsistencyLevel"] = "eventual"
        response = httpx.get(url, params=params, headers=headers, timeout=30)
        if response.status_code >= 400:
            raise RuntimeError(f"Microsoft Graph returned {response.status_code}")
        if not response.content:
            return {}
        return response.json()

    def _principal(self) -> str:
        """The Graph path of the mailbox owner: /me for a signed-in user, /users/{name} for the app-only mode."""
        if microsoft_refresh():
            return "/me"
        _tenant, _client_id, _secret, user = company_microsoft_app()
        if not user.strip():
            raise GraphNotConfigured("Outlook is not configured for this company.")
        return "/users/" + quote(user.strip())

    def _access_token(self) -> str:
        if self._token:
            return self._token
        if connection_needs_reconnect("microsoft"):
            raise GraphNotConfigured("Microsoft needs to be reconnected.")
        refresh = microsoft_refresh()
        if refresh:
            tenant = (self.settings.microsoft_oauth_tenant or "common").strip() or "common"
            response = httpx.post(
                f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
                data={
                    "client_id": self.settings.microsoft_oauth_client_id.strip(),
                    "client_secret": self.settings.microsoft_oauth_client_secret,
                    "refresh_token": refresh,
                    "grant_type": "refresh_token",
                },
                timeout=30,
            )
            payload = response.json() if response.content else {}
            if response.status_code >= 400:
                if payload.get("error") == "invalid_grant":
                    note_reconnect("microsoft")
                    raise GraphNotConfigured("Microsoft needs to be reconnected.")
                raise RuntimeError(f"Microsoft sign-in returned {response.status_code}")
            rotated = str(payload.get("refresh_token") or "")
            if rotated:
                note_rotated_refresh("microsoft", rotated)
            self._token = payload.get("access_token") or ""
            if not self._token:
                raise RuntimeError("Microsoft sign-in did not return a token.")
            return self._token
        tenant, client_id, secret, _user = company_microsoft_app()
        if not (tenant.strip() and client_id.strip() and secret.strip()):
            raise GraphNotConfigured("Outlook is not configured for this company.")
        response = httpx.post(
            f"https://login.microsoftonline.com/{tenant.strip()}/oauth2/v2.0/token",
            data={
                "client_id": client_id.strip(),
                "client_secret": secret,
                "scope": "https://graph.microsoft.com/.default",
                "grant_type": "client_credentials",
            },
            timeout=30,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Microsoft sign-in returned {response.status_code}")
        self._token = response.json().get("access_token") or ""
        if not self._token:
            raise RuntimeError("Microsoft sign-in did not return a token.")
        return self._token


def _people(value: str | list | None, kind: str | None = None) -> list[dict[str, Any]]:
    parts = value if isinstance(value, list) else str(value or "").replace(";", ",").split(",")
    found = []
    for part in parts:
        address = str(part).strip()
        if address:
            person: dict[str, Any] = {"emailAddress": {"address": address}}
            if kind:
                person["type"] = kind
            found.append(person)
    return found


def _outgoing(to: str, subject: str, body: str, cc: str | None) -> dict[str, Any]:
    return {
        "subject": subject,
        "body": {"contentType": "Text", "content": body},
        "toRecipients": _people(to),
        "ccRecipients": _people(cc),
    }


def _event_body(fields: dict[str, Any]) -> dict[str, Any]:
    """The Graph event for the fields given; a field left out is left alone on an update."""
    zone = str(fields.get("time_zone") or "UTC")
    body: dict[str, Any] = {}
    if fields.get("subject") is not None:
        body["subject"] = fields["subject"]
    if fields.get("start") is not None:
        body["start"] = {"dateTime": fields["start"], "timeZone": zone}
    if fields.get("end") is not None:
        body["end"] = {"dateTime": fields["end"], "timeZone": zone}
    if fields.get("attendees") is not None:
        body["attendees"] = _people(fields["attendees"], "required")
    if fields.get("location") is not None:
        body["location"] = {"displayName": fields["location"]}
    if fields.get("body") is not None:
        body["body"] = {"contentType": "Text", "content": fields["body"]}
    return body


def _next_link(value: object) -> str | None:
    """A page cursor is only ever a next-page link on Graph itself; anything else is no cursor."""
    text = str(value or "")
    return text if text.startswith(GRAPH + "/") else None


def _attachment_text(item: dict[str, Any]) -> str:
    import base64

    from app.connectors.file_text import attachment_body_text

    content = item.get("contentBytes") or ""
    if not content or int(item.get("size") or 0) > ATTACHMENT_BYTES:
        return ""
    return attachment_body_text(str(item.get("name") or ""), str(item.get("contentType") or ""), base64.b64decode(content))


def _mail(item: dict[str, Any]) -> dict[str, Any]:
    from app.connectors.mail_text import clean_email_body

    sender = ((item.get("from") or {}).get("emailAddress") or {}).get("address") or ""
    raw = (item.get("body") or {}).get("content") or item.get("bodyPreview") or ""
    body, cleaned_characters = clean_email_body(raw)
    return {
        "id": item.get("id"),
        "from": sender,
        "subject": item.get("subject") or "",
        "date": (item.get("receivedDateTime") or "")[:10],
        "body": body,
        "cleaned_characters": cleaned_characters,
    }


def _event(item: dict[str, Any]) -> dict[str, Any]:
    start = (item.get("start") or {}).get("dateTime") or ""
    end = (item.get("end") or {}).get("dateTime") or ""
    organizer = ((item.get("organizer") or {}).get("emailAddress") or {}).get("address") or ""
    attendees = [
        ((person.get("emailAddress") or {}).get("address") or "")
        for person in item.get("attendees") or []
    ]
    lines = [
        item.get("subject") or "",
        f"Start: {start}",
        f"End: {end}",
        f"Location: {(item.get('location') or {}).get('displayName') or ''}",
        f"Organizer: {organizer}",
        "Attendees: " + ", ".join(person for person in attendees if person),
        (item.get("body") or {}).get("content") or item.get("bodyPreview") or "",
    ]
    return {
        "id": item.get("id"),
        "name": item.get("subject") or "(no title)",
        "date": start[:10],
        "author": organizer,
        "text": "\n".join(line for line in lines if line),
    }


def _window(date_from: str | None, date_to: str | None) -> tuple[str, str]:
    today = date.today()
    start = date_from or (today - timedelta(days=30)).isoformat()
    end = date_to or (today + timedelta(days=90)).isoformat()
    return f"{start}T00:00:00Z", f"{end}T23:59:59Z"
