"""Gmail date questions use the company timezone."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.connectors.gmail import GmailClient, gmail_query
from app.tools.basic import gmail
from tests.conftest import make_settings


def _seconds(*parts: int) -> int:
    return int(datetime(*parts, tzinfo=timezone.utc).timestamp())


def test_dates_become_unix_seconds_in_the_company_timezone():
    assert gmail_query("", None, "2026-12-02", "2026-12-02", None, "Asia/Jerusalem") == (
        f"after:{_seconds(2026, 12, 1, 22)} before:{_seconds(2026, 12, 2, 22)}"
    )


@pytest.mark.asyncio
async def test_a_date_listing_returns_up_to_fifty_with_local_times_and_a_total(monkeypatch):
    limits = []

    def search(self, query, author, date_from, date_to, label, limit, cursor):
        limits.append(limit)
        return [{"id": "m1", "subject": "Hello", "date": "Wed, 02 Dec 2026 07:47:39 -0800"}], "next"

    monkeypatch.setattr(GmailClient, "configured", lambda self: True)
    monkeypatch.setattr(GmailClient, "search", search)
    monkeypatch.setattr(GmailClient, "count", lambda self, *args: 73)
    ctx = SimpleNamespace(settings=make_settings(timezone="Asia/Jerusalem"))

    result = await gmail.search_items(ctx, "", date_from="2026-12-02")
    assert result["items"][0]["date"] == "2026-12-02 17:47"
    assert (result["total"], result["more_results"], result["next_cursor"]) == (73, True, "next")
    await gmail.list_items(ctx, date_from="2026-12-02")
    await gmail.search_items(ctx, "invoice", date_from="2026-12-02")
    await gmail.search_items(ctx, "invoice")
    assert limits == [50, 50, 10, 10]
