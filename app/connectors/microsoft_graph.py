"""Microsoft Graph for Outlook mail and Outlook calendar. Calls are synchronous."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from urllib.parse import quote

import httpx

from app.config import Settings

GRAPH = "https://graph.microsoft.com/v1.0"


class GraphNotConfigured(RuntimeError):
    pass


class GraphClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._token = ""

    def configured(self) -> bool:
        return self.settings.microsoft_configured

    def messages(
        self,
        query: str,
        author: str | None,
        date_from: str | None,
        date_to: str | None,
        limit: int,
        skip: int,
    ) -> tuple[list[dict[str, Any]], int | None]:
        terms = [query] if query else []
        if author:
            terms.append(f"from:{author}")
        if date_from:
            terms.append(f"received>={date_from}")
        if date_to:
            terms.append(f"received<={date_to}")
        user = quote(self.settings.microsoft_user.strip())
        if terms:
            response = self._get(
                f"/users/{user}/messages",
                {"$search": '"' + " ".join(terms) + '"', "$top": str(limit)},
                search=True,
            )
            rows = response.get("value") or []
            return [_mail(item) for item in rows], None
        response = self._get(
            f"/users/{user}/messages",
            {"$top": str(limit), "$skip": str(skip), "$orderby": "receivedDateTime desc"},
        )
        rows = response.get("value") or []
        next_skip = skip + limit if response.get("@odata.nextLink") else None
        return [_mail(item) for item in rows], next_skip

    def read_message(self, message_id: str) -> dict[str, Any]:
        user = quote(self.settings.microsoft_user.strip())
        item = self._get(f"/users/{user}/messages/{message_id}")
        attachments = self._get(f"/users/{user}/messages/{message_id}/attachments").get("value") or []
        presented = _mail(item)
        presented["attachments"] = [
            {"id": row.get("id"), "name": row.get("name")}
            for row in attachments
            if row.get("name")
        ]
        return presented

    def attachment_text(self, message_id: str, attachment_id: str) -> str:
        user = quote(self.settings.microsoft_user.strip())
        item = self._get(f"/users/{user}/messages/{message_id}/attachments/{attachment_id}")
        content = item.get("contentBytes") or ""
        if not content:
            return ""
        import base64

        return base64.b64decode(content).decode("utf-8", errors="replace")

    def events(
        self,
        query: str,
        date_from: str | None,
        date_to: str | None,
        limit: int,
    ) -> list[dict[str, Any]]:
        start, end = _window(date_from, date_to)
        user = quote(self.settings.microsoft_user.strip())
        response = self._get(
            f"/users/{user}/calendarView",
            {"startDateTime": start, "endDateTime": end, "$top": str(limit)},
        )
        rows = [_event(item) for item in response.get("value") or []]
        if query:
            needle = query.lower()
            rows = [row for row in rows if needle in row["text"].lower() or needle in row["name"].lower()]
        return rows

    def read_event(self, event_id: str) -> dict[str, Any]:
        user = quote(self.settings.microsoft_user.strip())
        return _event(self._get(f"/users/{user}/events/{event_id}"))

    def _get(self, path: str, params: dict | None = None, search: bool = False) -> dict[str, Any]:
        if not self.configured():
            raise GraphNotConfigured("Microsoft 365 is not configured.")
        headers = {"Authorization": "Bearer " + self._access_token()}
        if search:
            headers["ConsistencyLevel"] = "eventual"
        response = httpx.get(GRAPH + path, params=params, headers=headers, timeout=30)
        if response.status_code >= 400:
            raise RuntimeError(f"Microsoft Graph returned {response.status_code}")
        if not response.content:
            return {}
        return response.json()

    def _access_token(self) -> str:
        if self._token:
            return self._token
        tenant = self.settings.microsoft_tenant_id.strip()
        response = httpx.post(
            f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
            data={
                "client_id": self.settings.microsoft_client_id.strip(),
                "client_secret": self.settings.microsoft_client_secret,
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


def _mail(item: dict[str, Any]) -> dict[str, Any]:
    sender = ((item.get("from") or {}).get("emailAddress") or {}).get("address") or ""
    body = (item.get("body") or {}).get("content") or item.get("bodyPreview") or ""
    return {
        "id": item.get("id"),
        "from": sender,
        "subject": item.get("subject") or "",
        "date": (item.get("receivedDateTime") or "")[:10],
        "body": body,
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
