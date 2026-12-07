"""Outlook paging and attachment text."""

from __future__ import annotations

import base64
import io

import pytest

from app.connectors import microsoft_graph
from app.connectors.microsoft_graph import GRAPH, GraphClient
from tests.conftest import make_settings


def _docx(text: str) -> bytes:
    from docx import Document

    document = Document()
    document.add_paragraph(text)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _xlsx() -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    book.active.append(["item", "qty"])
    book.active.append(["bolts", 12])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _attachment(name: str, mime: str, data: bytes, **extra) -> dict:
    return {
        "id": name, "name": name, "contentType": mime, "size": len(data),
        "contentBytes": base64.b64encode(data).decode(), **extra,
    }


@pytest.fixture
def graph(monkeypatch):
    client = GraphClient(make_settings())
    monkeypatch.setattr(client, "configured", lambda: True)
    monkeypatch.setattr(client, "_principal", lambda: "/me")
    calls: list[str] = []
    pages: dict[str, dict] = {}

    def request(url, params, search):
        calls.append(url)
        return pages[url if url in pages else url.split("?")[0]]

    monkeypatch.setattr(client, "_request", request)
    client.pages, client.calls = pages, calls
    return client


def test_mail_paging_follows_graph_next_links(graph):
    second = GRAPH + "/me/messages?$skiptoken=abc"
    graph.pages[GRAPH + "/me/messages"] = {"value": [{"id": "m1"}], "@odata.nextLink": second}
    graph.pages[second] = {"value": [{"id": "m2"}]}
    rows, cursor = graph.messages("", None, None, None, 1)
    assert [row["id"] for row in rows] == ["m1"] and cursor == second
    rows, cursor = graph.messages("", None, None, None, 1, cursor)
    assert [row["id"] for row in rows] == ["m2"] and cursor is None


def test_a_cursor_is_only_a_graph_link(graph):
    graph.pages[GRAPH + "/me/messages"] = {"value": [{"id": "m1"}]}
    rows, _cursor = graph.messages("", None, None, None, 1, "https://evil.example/steal")
    assert [row["id"] for row in rows] == ["m1"]  # ignored, so the first page
    assert all(call.startswith(GRAPH) for call in graph.calls)
    with pytest.raises(RuntimeError):
        graph._get_url("https://evil.example/steal")


def test_calendar_paging_and_filter(graph):
    nxt = GRAPH + "/me/calendarView?$skiptoken=z"
    event = lambda i, name: {"id": i, "subject": name, "start": {"dateTime": "2026-01-02T10:00:00"}}
    graph.pages[GRAPH + "/me/calendarView"] = {"value": [event("e1", "Dentist")], "@odata.nextLink": nxt}
    graph.pages[nxt] = {"value": [event("e2", "Board"), event("e3", "Dentist 2")]}
    rows, cursor = graph.events("", None, None, 1)
    assert [row["id"] for row in rows] == ["e1"] and cursor == nxt
    rows, cursor = graph.events("dentist", None, None, 1, cursor)
    assert [row["id"] for row in rows] == ["e3"] and cursor is None


def test_attachment_text_uses_the_document_extractors(graph):
    graph.pages[GRAPH + "/me/messages/m/attachments"] = {"value": [
        _attachment("a.docx", "application/octet-stream", _docx("Quote total 900")),
        _attachment("b.xlsx", "application/octet-stream", _xlsx()),
        _attachment("logo.png", "image/png", b"\x89PNG"),
        _attachment("inline.docx", "application/octet-stream", _docx("signature"), isInline=True),
        _attachment("big.docx", "application/octet-stream", _docx("huge"), size=microsoft_graph.ATTACHMENT_BYTES + 1),
        {"id": "item", "name": "forwarded", "@odata.type": "#microsoft.graph.itemAttachment"},
    ]}
    found = dict(graph.attachment_texts("m"))
    assert "Quote total 900" in found["a.docx"]
    assert "bolts" in found["b.xlsx"] and "12" in found["b.xlsx"]
    assert set(found) == {"a.docx", "b.xlsx"}
    graph.pages[GRAPH + "/me/messages/m/attachments/a.docx"] = _attachment("a.docx", "application/octet-stream", _docx("Quote total 900"))
    assert "Quote total 900" in graph.attachment_text("m", "a.docx")
    graph.pages[GRAPH + "/me/messages/m/attachments/t.txt"] = _attachment("t.txt", "text/plain", "héllo".encode())
    assert graph.attachment_text("m", "t.txt") == "héllo"


def test_mail_sync_adds_attachment_text(monkeypatch):
    from app.knowledge import sync

    class Fake:
        def __init__(self, _settings): ...
        def configured(self): return True
        def messages(self, *args): return [{"id": "m1"}], None
        def read_message(self, _id): return {"subject": "Quote", "body": "See attached", "date": "2026-01-01", "from": "a@b.c", "attachments": [{"id": "x", "name": "q.docx"}]}
        def attachment_texts(self, _id): return [("q.docx", "Total 900")]

    monkeypatch.setattr("app.connectors.microsoft_graph.GraphClient", Fake)
    items = sync._collect_outlook_mail(make_settings())
    assert "See attached" in items[0]["text"] and "Attachment: q.docx\nTotal 900" in items[0]["text"]


def test_gmail_attachments_use_the_shared_extractors(monkeypatch):
    from app.connectors.gmail import GmailClient

    blobs = {"1": _docx("Invoice 557 total"), "2": _xlsx(), "3": b"plain text", "4": b"\x89PNG", "5": _docx("x" * 10)}

    class Api:
        def __init__(self): self.id = None
        def users(self): return self
        def messages(self): return self
        def attachments(self): return self
        def get(self, userId, messageId, id): self.id = id; return self
        def execute(self): return {"data": base64.urlsafe_b64encode(blobs[self.id]).decode()}

    client = GmailClient(make_settings())
    monkeypatch.setattr(client, "_api", lambda: Api())
    assert "Invoice 557" in client.attachment_text("m", "1", "a.docx")
    assert "Invoice 557" in client.attachment_text("m", "1")  # no name: the bytes decide
    assert "bolts" in client.attachment_text("m", "2", "b.xlsx")
    assert client.attachment_text("m", "4", "logo.png") == ""
    found = client.attachment_texts("m", [{"id": key, "name": name} for key, name in
                                          (("1", "a.docx"), ("2", "b.xlsx"), ("3", "c.txt"), ("4", "d.png"), ("5", "e.docx"), ("1", "f.docx"), ("2", "g.xlsx"))])
    assert [name for name, _text in found] == ["a.docx", "b.xlsx", "c.txt", "e.docx", "f.docx"]  # five, the image skipped


def test_gmail_sync_adds_attachment_text(monkeypatch):
    from app.knowledge import sync

    class Fake:
        def __init__(self, _settings): ...
        def configured(self): return True
        def search(self, *args): return [{"id": "g1"}], None
        def read(self, _id): return {"subject": "Quote", "body": "See attached", "date": "2026-01-01", "from": "a@b.c", "attachments": [{"id": "x", "name": "q.pdf"}]}
        def attachment_texts(self, _id, attachments): return [("q.pdf", "Total 900")]

    monkeypatch.setattr("app.connectors.gmail.GmailClient", Fake)
    items = sync._collect_gmail(make_settings())
    assert "Attachment: q.pdf\nTotal 900" in items[0]["text"]
