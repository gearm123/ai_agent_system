"""Google Calendar API. Calls are synchronous; tools run them in a thread."""

from __future__ import annotations

from typing import Any

from app.config import Settings
from app.companies import company_service_account, connection_needs_reconnect, google_refresh
from app.connectors.google_workspace import GoogleNotConfigured, delegated_service, user_service

CALENDAR_SCOPE = ["https://www.googleapis.com/auth/calendar.readonly"]
PAST_DAYS = 90
FUTURE_DAYS = 180


class CalendarClient:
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
        date_from: str | None,
        date_to: str | None,
        calendar_id: str,
        limit: int,
        page_token: str | None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        kwargs: dict[str, Any] = {
            "calendarId": calendar_id or "primary",
            "singleEvents": True,
            "orderBy": "startTime",
            "maxResults": max(1, min(limit, 50)),
        }
        if query:
            kwargs["q"] = query
        if date_from:
            kwargs["timeMin"] = f"{date_from}T00:00:00Z"
        if date_to:
            kwargs["timeMax"] = f"{date_to}T23:59:59Z"
        if page_token:
            kwargs["pageToken"] = page_token
        response = self._api().events().list(**kwargs).execute()
        return [_event(item) for item in response.get("items") or []], response.get("nextPageToken")

    def events_between(self, date_from: str, date_to: str, calendar_id: str = "primary", cap: int = 200) -> list[dict[str, Any]]:
        """Events inside a window, paging past the first page."""
        rows: list[dict[str, Any]] = []
        token = None
        while len(rows) < cap:
            batch, token = self.search("", date_from, date_to, calendar_id, 50, token)
            rows.extend(batch)
            if not token or not batch:
                break
        return rows

    def read(self, event_id: str, calendar_id: str) -> dict[str, Any]:
        item = self._api().events().get(calendarId=calendar_id or "primary", eventId=event_id).execute()
        return _event(item)

    def _api(self):
        if self._service is None:
            if connection_needs_reconnect("google") and not google_refresh():
                raise GoogleNotConfigured("Google needs to be reconnected.")
            token = google_refresh()
            if token:
                self._service = user_service(self.settings, token, CALENDAR_SCOPE, "calendar", "v3")
            else:
                self._service = delegated_service(self.settings, CALENDAR_SCOPE, "calendar", "v3")
        return self._service


def _event(item: dict[str, Any]) -> dict[str, Any]:
    start = (item.get("start") or {}).get("dateTime") or (item.get("start") or {}).get("date") or ""
    end = (item.get("end") or {}).get("dateTime") or (item.get("end") or {}).get("date") or ""
    organizer = (item.get("organizer") or {}).get("email") or ""
    attendees = [
        person.get("email") or person.get("displayName") or ""
        for person in item.get("attendees") or []
    ]
    lines = [
        item.get("summary") or "",
        f"Start: {start}",
        f"End: {end}",
        f"Location: {item.get('location') or ''}",
        f"Organizer: {organizer}",
        "Attendees: " + ", ".join(person for person in attendees if person),
        item.get("description") or "",
    ]
    return {
        "id": item.get("id"),
        "name": item.get("summary") or "(no title)",
        "date": start[:10],
        "author": organizer,
        "text": "\n".join(line for line in lines if line),
    }
