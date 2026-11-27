"""Build each company's meaning index and file catalog.

A scheduled run keeps it current. Connecting a source, or changing its folders,
queues a run immediately.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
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
from app.knowledge.catalog import (
    build_source_map,
    catalog_digest,
    catalog_hashes,
    delete_catalog,
    describe_item,
    known_item_ids,
    save_catalog,
)
from app.connectors.google_drive import GoogleDriveClient
from app.connectors.imap_smtp import MailClient
from app.db.repositories import customer_source_names
from app.knowledge.index import DOCUMENT_TASK, replace_item_chunks, split_chunks
from app.llm.gemini_client import GeminiClient
from app.tools.documents import extract_csv, extract_docx_text, extract_pdf_text, extract_spreadsheet, extract_text_file
from app.tools.drive import _table_text
from app.tools.web import _is_public_url

logger = logging.getLogger(__name__)

FILE_LIMIT = 20
MAIL_LIMIT = 30
PAGE_LIMIT = 5


async def sync_customer(
    session: AsyncSession,
    settings: Settings,
    gemini: GeminiClient,
    customer_id: str,
    source: str | None = None,
) -> dict:
    sources = await customer_source_names(session, customer_id)
    if sources is None:
        return {"error": "Company not found."}
    if source:
        sources = [source] if source in sources else []
        if not sources:
            await _status(session, customer_id, source, "failed", 0, 0, 0, "Source is not enabled.", utcnow(), processed=0, failed=0)
            return {"error": "Source is not enabled.", "customer_id": customer_id, "sources": {}}
    company = await load_company(session, settings, customer_id)
    bound = overlay(settings, company)
    token = current_company.set(company)
    report: dict[str, dict] = {}
    try:
        for name in sources:
            report[name] = await _sync_source(session, bound, gemini, customer_id, name)
    finally:
        await flush_connection_events(session, bound)
        current_company.reset(token)
    return {"customer_id": customer_id, "sources": report}


async def _sync_source(session, settings, gemini, customer_id: str, source: str) -> dict:
    started = utcnow()
    await _status(session, customer_id, source, "running", 0, 0, 0, None, started, processed=0, failed=0, finish=False)
    try:
        if source == "drive":
            entries = await asyncio.to_thread(_drive_plan, settings)
        else:
            entries = await _collect(settings, source, session, customer_id)
    except Exception as exc:
        await _status(session, customer_id, source, "failed", 0, 0, 0, str(exc), started, processed=0, failed=0)
        return {"error": str(exc)}
    found = len(entries)
    existing = await _hashes(session, customer_id, source)
    catalog = await catalog_hashes(session, customer_id, source)
    seen: set[str] = set()
    chunks = 0
    changed = 0
    processed = 0
    failed = 0
    model = settings.gemini_model
    await _touch(session, customer_id, source, found, processed, failed, started)
    for entry in entries:
        if source == "drive" and entry[1].get("id"):
            seen.add(str(entry[1]["id"]))
        try:
            item = await asyncio.to_thread(_load_drive_file, settings, entry[0], entry[1]) if source == "drive" else entry
        except Exception as exc:
            logger.warning("Could not read a %s item: %s", source, exc)
            failed += 1
            await _touch(session, customer_id, source, found, processed, failed, started)
            continue
        item_id = str(item.get("item_id") or "")
        if not item_id:
            failed += 1
            await _touch(session, customer_id, source, found, processed, failed, started)
            continue
        seen.add(item_id)
        if item.get("failed"):
            logger.warning("Could not read %s %s: %s", source, item_id, item.get("error") or "read failed")
            failed += 1
            await _touch(session, customer_id, source, found, processed, failed, started)
            continue
        text = item.get("text") or ""
        image = item.pop("image", None)
        mime = item.pop("mime", None)
        if not isinstance(image, bytes):
            image = None
        text_digest = hashlib.sha256(text.encode()).hexdigest()
        digest = catalog_digest(text, image)
        need_embed = bool(text.strip()) and existing.get(item_id) != text_digest
        need_catalog = catalog.get(item_id) != digest
        try:
            if need_catalog:
                described = await describe_item(gemini, model, item, text, image, mime)
                await save_catalog(
                    session,
                    customer_id=customer_id,
                    source=source,
                    item=item,
                    entry=described,
                    content_hash=digest if described.get("generated") else None,
                )
            if need_embed:
                pieces = []
                for passage in split_chunks(text):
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
                await _save_hash(session, customer_id, source, item_id, text_digest)
                changed += 1
            processed += 1
        except Exception as exc:
            logger.warning("Catalog item failed customer=%s source=%s item=%s: %s", customer_id, source, item_id, exc)
            failed += 1
        image = None
        await _touch(session, customer_id, source, found, processed, failed, started)
    removed_ids = sorted((set(existing) | await known_item_ids(session, customer_id, source)) - seen)
    if removed_ids:
        await session.execute(
            delete(KnowledgeChunk).where(
                KnowledgeChunk.customer_id == customer_id,
                KnowledgeChunk.source == source,
                KnowledgeChunk.item_id.in_(removed_ids),
            )
        )
        await session.execute(
            delete(IndexedItem).where(
                IndexedItem.customer_id == customer_id,
                IndexedItem.source == source,
                IndexedItem.item_id.in_(removed_ids),
            )
        )
        await delete_catalog(session, customer_id, source, removed_ids)
        await session.commit()
    try:
        await build_source_map(session, gemini, model, customer_id, source, "ready")
    except Exception:
        logger.warning("Source map failed for %s %s", customer_id, source, exc_info=True)
    result = {
        "items": found,
        "changed": changed,
        "chunks": chunks,
        "removed": len(removed_ids),
        "processed": processed,
        "failed": failed,
    }
    await _status(
        session,
        customer_id,
        source,
        "ready",
        found,
        chunks,
        len(removed_ids),
        None,
        started,
        processed=processed,
        failed=failed,
    )
    return result


async def _collect(settings: Settings, source: str, session: AsyncSession, customer_id: str) -> list[dict]:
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


def _drive_plan(settings: Settings) -> list[tuple[str, dict]]:
    client = GoogleDriveClient(settings)
    if not client.configured():
        raise RuntimeError("Drive is not configured")
    plan = []
    for folder, folder_id in settings.drive_folders.items():
        for meta in client.list_folder(folder_id, FILE_LIMIT):
            if meta.get("mimeType") == "application/vnd.google-apps.folder":
                continue
            plan.append((folder, meta))
    return plan


def _load_drive_file(settings: Settings, folder: str, meta: dict) -> dict:
    """Download one file. A failed download stays in the source so the next sync retries it."""
    client = GoogleDriveClient(settings)
    name = meta.get("name") or meta.get("id") or ""
    mime = meta.get("mimeType") or ""
    item = {
        "item_id": meta.get("id"),
        "name": name or meta.get("id"),
        "folder": folder,
        "path": folder,
        "text": "",
        "item_date": (meta.get("modifiedTime") or "")[:10] or None,
        "item_type": _kind(name, mime),
    }
    try:
        data = client.download(meta["id"], mime)
        text = _file_text(name, mime, data)
    except Exception as exc:
        item["failed"] = True
        item["error"] = str(exc)
        return item
    item["text"] = text
    scan = mime.startswith("image/") or (not text.strip() and (mime == "application/pdf" or name.lower().endswith(".pdf")))
    if scan and data:
        item["image"] = data
        item["mime"] = mime or "application/octet-stream"
    return item


def _collect_email(settings: Settings) -> list[dict]:
    client = MailClient(settings)
    if not settings.imap_configured:
        raise RuntimeError("Email is not configured")
    items = []
    for row in client.list_messages("INBOX", False, MAIL_LIMIT):
        message = client.read_message(str(row.get("id")))
        text = message.get("body") or ""
        items.append(
            {
                "item_id": str(row.get("id")),
                "name": message.get("subject") or str(row.get("id")),
                "text": text,
                "path": "INBOX",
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
                items.append(
                    {
                        "item_id": url,
                        "name": url,
                        "text": text,
                        "path": urlparse(url).path or "/",
                        "item_type": "web_page",
                    }
                )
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
            "path": row.parent or "",
            "folder": row.parent or "",
            "item_type": row.item_type,
            "item_date": row.item_date,
            "author": row.author,
            "owner_id": row.author,
        }
        for row in result.scalars().all()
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
        items.append(
            {
                "item_id": row["id"],
                "name": message.get("subject") or row["id"],
                "text": text,
                "path": "INBOX",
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
            "path": "primary",
            "item_type": "event",
            "item_date": row.get("date") or None,
            "author": row.get("author"),
        }
        for row in rows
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
        items.append(
            {
                "item_id": row["id"],
                "name": message.get("subject") or row["id"],
                "text": text,
                "path": "Inbox",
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
            "path": "calendar",
            "item_type": "event",
            "item_date": row.get("date") or None,
            "author": row.get("author"),
        }
        for row in rows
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


async def _touch(session, customer_id: str, source: str, found: int, processed: int, failed: int, started) -> None:
    await _status(
        session,
        customer_id,
        source,
        "running",
        found,
        0,
        0,
        None,
        started,
        processed=processed,
        failed=failed,
        finish=False,
    )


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
    *,
    processed: int = 0,
    failed: int = 0,
    finish: bool = True,
) -> None:
    row = await session.get(SourceSync, (customer_id, source))
    if row is None:
        row = SourceSync(
            customer_id=customer_id,
            source=source,
            status=status,
            items=0,
            processed=0,
            failed=0,
            chunks=0,
            removed=0,
        )
        session.add(row)
    row.status = status
    row.items = items
    row.processed = processed
    row.failed = failed
    if finish:
        row.chunks = chunks
        row.removed = removed
    row.error = error
    row.started_at = started
    row.finished_at = utcnow() if finish else None
    await session.commit()


async def sync_all(session: AsyncSession, settings: Settings, gemini: GeminiClient) -> None:
    from app.db.models import Customer

    result = await session.execute(select(Customer.id))
    for customer_id in result.scalars().all():
        await sync_customer(session, settings, gemini, customer_id)
