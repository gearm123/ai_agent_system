"""Build each company's meaning index. A scheduled run of scripts/sync_knowledge.py keeps it current."""

from __future__ import annotations

import asyncio
import hashlib
import re
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies import current_company, load_company, overlay
from app.companies.events import flush_connection_events
from app.config import Settings
from app.db.models import IndexedItem, KnowledgeChunk, SourceSync, UploadedItem, utcnow
from app.connectors.google_drive import GoogleDriveClient
from app.connectors.imap_smtp import MailClient
from app.db.repositories import customer_source_names
from app.knowledge.index import DOCUMENT_TASK, replace_item_chunks, split_chunks
from app.llm.gemini_client import GeminiClient
from app.tools.documents import extract_csv, extract_docx_text, extract_pdf_text, extract_spreadsheet, extract_text_file
from app.tools.drive import _table_text
from app.tools.web import _is_public_url

FILE_LIMIT = 20
MAIL_LIMIT = 30
PAGE_LIMIT = 5


async def sync_customer(
    session: AsyncSession,
    settings: Settings,
    gemini: GeminiClient,
    customer_id: str,
) -> dict:
    sources = await customer_source_names(session, customer_id)
    if sources is None:
        return {"error": "Company not found."}
    company = await load_company(session, settings, customer_id)
    bound = overlay(settings, company)
    token = current_company.set(company)
    report: dict[str, dict] = {}
    try:
        for source in sources:
            report[source] = await _sync_source(session, bound, gemini, customer_id, source)
    finally:
        await flush_connection_events(session, bound)
        current_company.reset(token)
    return {"customer_id": customer_id, "sources": report}


async def _sync_source(session, settings, gemini, customer_id: str, source: str) -> dict:
    started = utcnow()
    try:
        items = await _collect(settings, source, session, customer_id)
    except Exception as exc:
        await _status(session, customer_id, source, "error", 0, 0, 0, str(exc), started)
        return {"error": str(exc)}
    existing = await _hashes(session, customer_id, source)
    seen: set[str] = set()
    chunks = 0
    changed = 0
    for item in items:
        item_id = str(item["item_id"])
        seen.add(item_id)
        digest = hashlib.sha256((item.get("text") or "").encode()).hexdigest()
        if existing.get(item_id) == digest:
            continue
        pieces = []
        for passage in split_chunks(item["text"]):
            vector = await gemini.embed(passage, task_type=DOCUMENT_TASK)
            pieces.append((passage, vector))
        chunks += await replace_item_chunks(
            session,
            customer_id=customer_id,
            source=source,
            item_id=item_id,
            item_name=item["name"],
            folder=item.get("folder"),
            owner_id=item.get("owner_id"),
            item_date=item.get("item_date"),
            item_type=item.get("item_type"),
            author=item.get("author"),
            pieces=pieces,
        )
        await _save_hash(session, customer_id, source, item_id, digest)
        changed += 1
    removed = [item_id for item_id in existing if item_id not in seen]
    if removed:
        await session.execute(
            delete(KnowledgeChunk).where(
                KnowledgeChunk.customer_id == customer_id,
                KnowledgeChunk.source == source,
                KnowledgeChunk.item_id.in_(removed),
            )
        )
        await session.execute(
            delete(IndexedItem).where(
                IndexedItem.customer_id == customer_id,
                IndexedItem.source == source,
                IndexedItem.item_id.in_(removed),
            )
        )
        await session.commit()
    result = {"items": len(items), "changed": changed, "chunks": chunks, "removed": len(removed)}
    await _status(session, customer_id, source, "ok", len(items), chunks, len(removed), None, started)
    return result


async def _collect(settings: Settings, source: str, session: AsyncSession, customer_id: str) -> list[dict]:
    if source == "drive":
        return await asyncio.to_thread(_collect_drive, settings)
    if source == "email":
        return await asyncio.to_thread(_collect_email, settings)
    if source == "website":
        return await _collect_website(settings)
    if source == "uploads":
        return await _collect_uploads(session, customer_id)
    if source == "gmail":
        return await asyncio.to_thread(_collect_gmail, settings)
    if source == "google_calendar":
        return await asyncio.to_thread(_collect_google_calendar, settings)
    if source == "outlook_mail":
        return await asyncio.to_thread(_collect_outlook_mail, settings)
    if source == "outlook_calendar":
        return await asyncio.to_thread(_collect_outlook_calendar, settings)
    return []


def _collect_drive(settings: Settings) -> list[dict]:
    client = GoogleDriveClient(settings)
    if not client.configured():
        raise RuntimeError("Drive is not configured")
    items = []
    for folder, folder_id in settings.drive_folders.items():
        for meta in client.list_folder(folder_id, FILE_LIMIT):
            if meta.get("mimeType") == "application/vnd.google-apps.folder":
                continue
            try:
                data = client.download(meta["id"], meta.get("mimeType") or "")
                text = _file_text(meta.get("name") or "", meta.get("mimeType") or "", data)
            except Exception:
                continue
            if not text.strip():
                continue
            items.append(
                {
                    "item_id": meta["id"],
                    "name": meta.get("name") or meta["id"],
                    "folder": folder,
                    "text": text,
                    "item_date": (meta.get("modifiedTime") or "")[:10] or None,
                    "item_type": _kind(meta.get("name") or "", meta.get("mimeType") or ""),
                }
            )
    return items


def _collect_email(settings: Settings) -> list[dict]:
    client = MailClient(settings)
    if not settings.imap_configured:
        raise RuntimeError("Email is not configured")
    items = []
    for row in client.list_messages("INBOX", False, MAIL_LIMIT):
        message = client.read_message(str(row.get("id")))
        text = message.get("body") or ""
        if not text.strip():
            continue
        items.append(
            {
                "item_id": str(row.get("id")),
                "name": message.get("subject") or str(row.get("id")),
                "text": text,
                "item_type": "email",
                "author": message.get("from"),
            }
        )
    return items


async def _collect_website(settings: Settings) -> list[dict]:
    base = settings.company_website_url.strip()
    if not base or not urlparse(base).scheme:
        raise RuntimeError("This company's website is not configured.")
    host = urlparse(base).hostname
    pending = [base]
    seen: set[str] = set()
    items = []
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        while pending and len(items) < PAGE_LIMIT:
            url = pending.pop(0)
            if url in seen or not await asyncio.to_thread(_is_public_url, url):
                continue
            if urlparse(url).hostname != host:
                continue
            seen.add(url)
            response = await client.get(url, headers={"User-Agent": "bot-system/0.1"})
            if response.status_code >= 400:
                continue
            raw = response.content[:1_000_000]
            text = trafilatura.extract(raw, url=url) or ""
            if text.strip():
                items.append({"item_id": url, "name": url, "text": text, "item_type": "web_page"})
            for link in re.findall(r'href=["\']([^"\']+)', raw.decode("utf-8", "ignore")):
                joined = urljoin(url, link)
                if joined not in seen:
                    pending.append(joined)
    return items


async def _collect_uploads(session: AsyncSession, customer_id: str) -> list[dict]:
    result = await session.execute(select(UploadedItem).where(UploadedItem.customer_id == customer_id))
    return [
        {
            "item_id": row.id,
            "name": row.name,
            "text": row.text or "",
            "item_type": row.item_type,
            "item_date": row.item_date,
            "author": row.author,
            "owner_id": row.author,
        }
        for row in result.scalars().all()
        if (row.text or "").strip()
    ]


def _collect_gmail(settings: Settings) -> list[dict]:
    from app.connectors.gmail import GmailClient

    client = GmailClient(settings)
    if not client.configured():
        raise RuntimeError("Gmail is not configured")
    rows, _token = client.search("", None, None, None, None, MAIL_LIMIT, None)
    items = []
    for row in rows:
        message = client.read(row["id"])
        text = message.get("body") or ""
        if not text.strip():
            continue
        items.append(
            {
                "item_id": row["id"],
                "name": message.get("subject") or row["id"],
                "text": text,
                "item_type": "email",
                "item_date": (message.get("date") or "")[:10] or None,
                "author": message.get("from"),
            }
        )
    return items


def _collect_google_calendar(settings: Settings) -> list[dict]:
    from app.connectors.google_calendar import CalendarClient

    client = CalendarClient(settings)
    if not client.configured():
        raise RuntimeError("Google Calendar is not configured")
    rows, _token = client.search("", None, None, "primary", MAIL_LIMIT, None)
    return [
        {
            "item_id": row["id"],
            "name": row.get("name") or row["id"],
            "text": row.get("text") or "",
            "item_type": "event",
            "item_date": row.get("date") or None,
            "author": row.get("author"),
        }
        for row in rows
        if (row.get("text") or "").strip()
    ]


def _collect_outlook_mail(settings: Settings) -> list[dict]:
    from app.connectors.microsoft_graph import GraphClient

    client = GraphClient(settings)
    if not client.configured():
        raise RuntimeError("Outlook mail is not configured")
    rows, _skip = client.messages("", None, None, None, MAIL_LIMIT, 0)
    items = []
    for row in rows:
        message = client.read_message(row["id"])
        text = message.get("body") or ""
        if not text.strip():
            continue
        items.append(
            {
                "item_id": row["id"],
                "name": message.get("subject") or row["id"],
                "text": text,
                "item_type": "email",
                "item_date": message.get("date") or None,
                "author": message.get("from"),
            }
        )
    return items


def _collect_outlook_calendar(settings: Settings) -> list[dict]:
    from app.connectors.microsoft_graph import GraphClient

    client = GraphClient(settings)
    if not client.configured():
        raise RuntimeError("Outlook calendar is not configured")
    rows = client.events("", None, None, MAIL_LIMIT)
    return [
        {
            "item_id": row["id"],
            "name": row.get("name") or row["id"],
            "text": row.get("text") or "",
            "item_type": "event",
            "item_date": row.get("date") or None,
            "author": row.get("author"),
        }
        for row in rows
        if (row.get("text") or "").strip()
    ]


def _kind(name: str, mime: str) -> str:
    lowered = name.lower()
    if lowered.endswith(".pdf") or mime == "application/pdf":
        return "pdf"
    if lowered.endswith(".docx") or mime.endswith("wordprocessingml.document"):
        return "docx"
    if lowered.endswith(".xlsx") or "spreadsheet" in mime:
        return "xlsx"
    if mime.startswith("text/") or lowered.endswith(".txt"):
        return "txt"
    return ""


def _file_text(name: str, mime: str, data: bytes) -> str:
    lowered = name.lower()
    if mime == "application/vnd.google-apps.document" or mime.startswith("text/"):
        return extract_text_file(data)
    if mime in {"application/vnd.google-apps.spreadsheet", "text/csv"} or lowered.endswith(".csv"):
        return _table_text(extract_csv(data))
    if lowered.endswith(".xlsx") or mime.endswith("spreadsheetml.sheet"):
        return _table_text(extract_spreadsheet(data))
    if lowered.endswith(".docx") or mime.endswith("wordprocessingml.document"):
        return extract_docx_text(data)
    if mime == "application/pdf" or lowered.endswith(".pdf"):
        return extract_pdf_text(data)
    try:
        return extract_text_file(data)
    except Exception:
        return ""


async def _hashes(session: AsyncSession, customer_id: str, source: str) -> dict[str, str]:
    result = await session.execute(
        select(IndexedItem).where(IndexedItem.customer_id == customer_id, IndexedItem.source == source)
    )
    return {row.item_id: row.content_hash for row in result.scalars().all()}


async def _save_hash(session: AsyncSession, customer_id: str, source: str, item_id: str, digest: str) -> None:
    row = await session.get(IndexedItem, (customer_id, source, item_id))
    if row is None:
        session.add(
            IndexedItem(
                customer_id=customer_id,
                source=source,
                item_id=item_id,
                content_hash=digest,
                updated_at=utcnow(),
            )
        )
    else:
        row.content_hash = digest
        row.updated_at = utcnow()
    await session.commit()


async def _status(
    session: AsyncSession,
    customer_id: str,
    source: str,
    status: str,
    items: int,
    chunks: int,
    removed: int,
    error: str | None,
    started,
) -> None:
    row = await session.get(SourceSync, (customer_id, source))
    if row is None:
        row = SourceSync(customer_id=customer_id, source=source, status=status, items=0, chunks=0, removed=0)
        session.add(row)
    row.status = status
    row.items = items
    row.chunks = chunks
    row.removed = removed
    row.error = error
    row.started_at = started
    row.finished_at = utcnow()
    await session.commit()


async def sync_all(session: AsyncSession, settings: Settings, gemini: GeminiClient) -> None:
    from app.db.models import Customer

    result = await session.execute(select(Customer.id))
    for customer_id in result.scalars().all():
        await sync_customer(session, settings, gemini, customer_id)
