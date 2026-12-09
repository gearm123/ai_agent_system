"""Build each company's file catalog.

A scheduled run keeps it current. Connecting a source, or changing its folders,
queues a run immediately. Each source keeps a short catalog of what exists.
Gmail catalogs the newest 50 messages. Drive summarizes every in-scope document. Other sources describe a small recent set.
Website and Drive text is also embedded for search_knowledge, unless semantic search is switched off.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.companies import current_company, load_company, overlay
from app.companies.events import flush_connection_events
from app.config import Settings
from app.core import sync_cost
from app.core.permissions import drive_scope_of
from app.db.models import CompanyRecord, CustomerSource, IndexedItem, Job, KnowledgeChunk, SourceItem, SourceSync, UploadedItem, utcnow
from app.knowledge.catalog import (
    build_source_map,
    catalog_digest,
    catalog_hashes,
    delete_catalog,
    describe_item,
    known_item_ids,
    mark_analysis,
    save_catalog,
    save_listing,
)
from app.knowledge import records
from app.knowledge.index import DOCUMENT_TASK, replace_item_chunks, split_chunks
from app.knowledge.sanitize import clean, clean_text
from app.connectors.file_text import file_text
from app.connectors.google_drive import GoogleDriveClient
from app.connectors.microsoft_drive import MicrosoftDriveClient
from app.knowledge import onedrive as onedrive_plan
from app.connectors.imap_smtp import MailClient
from app.db.repositories import customer_source_names, website_page_limit
from app.llm.gemini_client import GeminiClient
from app.queue.jobs import SYNC_KNOWLEDGE
from app.tools.site_crawl import Known, crawl

logger = logging.getLogger(__name__)


def _progress(message: str) -> None:
    """A line the sync command shows immediately. The final report still comes at the end."""
    print(message, flush=True)

ITEM_TIMEOUT = 90  # seconds allowed to read one item and summarize it
MAIL_LIMIT = 30
GMAIL_LIMIT = 50
READ_LIMIT = 20
FOLDER_LIST_LIMIT = 200
ACCOUNT_FILE_LIMIT = 200  # newest files synced when there are no folder limits
EMBED_SOURCES = ("website", "drive", "onedrive", records.SOURCE)
FILE_SOURCES = ("drive", "onedrive")  # sources of files that are opened and read
EMBED_CHARS = 200_000  # characters embedded per item
CONTENT_BYTES = 8 * 1024 * 1024
MAX_FILE_BYTES = 15 * 1024 * 1024  # larger files are not downloaded
MAX_TEXT_CHARS = 1_000_000  # extracted text kept per item
MEDIA_PREFIXES = ("image/", "video/", "audio/")
FOLDER_MIME = "application/vnd.google-apps.folder"
DOCUMENT_MIMES = {
    "application/pdf",
    "text/csv",
    "text/plain",
    "text/markdown",
    "application/vnd.google-apps.document",
    "application/vnd.google-apps.spreadsheet",
    "application/vnd.google-apps.presentation",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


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


def setup_hints(settings: Settings, company, sources) -> dict[str, str]:
    """The sources among these that this company has not set up, each with what is missing.

    A connection that needs reconnecting counts as set up, so its failure stays visible.
    """
    from app.connectors.gmail import GmailClient
    from app.connectors.google_calendar import CalendarClient
    from app.connectors.microsoft_graph import GraphClient

    bound = overlay(settings, company)
    checks = {
        "drive": (lambda: GoogleDriveClient(bound).configured(), "Drive is not configured"),
        "email": (lambda: bound.imap_configured, "Email is not configured"),
        "website": (lambda: bool(urlparse(bound.company_website_url.strip()).scheme), "This company's website is not configured."),
        "onedrive": (lambda: GraphClient(bound).configured(), "OneDrive is not configured"),
        "gmail": (lambda: GmailClient(bound).configured(), "Gmail is not configured"),
        "google_calendar": (lambda: CalendarClient(bound).configured(), "Google Calendar is not configured"),
        "outlook_mail": (lambda: GraphClient(bound).configured(), "Outlook mail is not configured"),
        "outlook_calendar": (lambda: GraphClient(bound).configured(), "Outlook calendar is not configured"),
    }
    checks[records.SOURCE] = (lambda: bool(records.company_catalogs(company)), "No API catalog is configured.")
    token = current_company.set(company)
    try:
        return {name: checks[name][1] for name in sources if name in checks and not checks[name][0]()}
    finally:
        current_company.reset(token)


async def _sync_source(session, settings, gemini, customer_id: str, source: str) -> dict:
    """Run one source; whatever happens, leave a final status behind."""
    started = utcnow()
    with sync_cost.metered():
        try:
            return await _run_source(session, settings, gemini, customer_id, source, started)
        except Exception as exc:
            logger.exception("Sync crashed customer=%s source=%s", customer_id, source)
            try:
                await session.rollback()
                await _status(session, customer_id, source, "failed", 0, 0, 0, f"Sync stopped: {exc}"[:500], started, processed=0, failed=0)
            except Exception:
                logger.exception("Could not record the failed status for %s %s", customer_id, source)
            return {"error": str(exc)}
        finally:
            await sync_cost.save(session, customer_id, source)


async def _run_source(session, settings, gemini, customer_id: str, source: str, started) -> dict:
    _progress(f"{source}: listing")
    await _status(session, customer_id, source, "running", 0, 0, 0, None, started, processed=0, failed=0, finish=False)
    try:
        truncated = False
        state: dict = {}
        chosen: dict[str, str] = {}
        if source == "drive":
            entries, truncated = await asyncio.to_thread(_drive_plan, settings)
        elif source == "onedrive":
            row = await session.get(SourceSync, (customer_id, source))
            entries, truncated, state, chosen = await asyncio.to_thread(
                _onedrive_plan, settings, onedrive_plan.load_state(row.delta_state if row else None)
            )
        else:
            entries = await _collect(settings, source, session, customer_id)
    except Exception as exc:
        await _status(session, customer_id, source, "failed", 0, 0, 0, str(exc), started, processed=0, failed=0)
        return {"error": str(exc)}
    found = len(entries)
    existing = await _hashes(session, customer_id, source)
    catalog = await catalog_hashes(session, customer_id, source)
    if source in FILE_SOURCES:
        _select_reads(
            entries,
            chosen if source == "onedrive" else {str(folder_id): name for name, folder_id in settings.drive_folders.items() if folder_id},
            set(),
        )
        opening = sum(1 for entry in entries if entry.get("analyze") and not entry.get("unchanged"))
        _progress(f"{source}: {found} files listed, {opening} will be opened")
    else:
        _progress(f"{source}: {found} items listed")
    seen: set[str] = set()
    chunks = 0
    changed = 0
    processed = 0
    failed = 0
    summary_model = settings.gemini_summary_model
    folder_model = settings.gemini_folder_model
    await _touch(session, customer_id, source, found, processed, failed, started)
    for entry in entries:
        listed = clean(entry["listing"] if source in FILE_SOURCES else {k: v for k, v in entry.items() if k not in ("text", "image")})
        item_id = str(listed.get("item_id") or "")
        if item_id:
            seen.add(item_id)
        try:
            result, embedded = await _sync_item(
                session, settings, gemini, customer_id, source, entry, catalog, summary_model
            )
            await session.commit()
        except Exception as exc:
            # Whatever broke, including a failed flush, costs this item only.
            logger.warning("Catalog item failed customer=%s source=%s item=%s: %s", customer_id, source, item_id, exc)
            await session.rollback()
            await _record_failure(session, customer_id, source, listed, _reason(exc))
            result, embedded = "failed", None
        if result == "processed":
            processed += 1
            if entry.get("track") and entry["track"][1]:
                state.setdefault("synced", {})[entry["track"][0]] = entry["track"][1]
            _progress(f"{source}: saved {listed.get('name') or item_id} ({processed} saved, {failed} failed)")
        elif result == "failed":
            failed += 1
        if embedded is not None:
            changed += 1
            chunks += embedded
        await _touch(session, customer_id, source, found, processed, failed, started)
        await sync_cost.save(session, customer_id, source)
        # Items are handled one at a time; a finished one keeps no content.
        entry.pop("text", None)
        entry.pop("image", None)
    known = await known_item_ids(session, customer_id, source)
    removed_ids = sorted((set(existing) | known) - seen)
    # An empty listing is a failed refresh, not proof that the source is empty.
    if not seen and (existing or known):
        removed_ids = []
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
        if source == records.SOURCE:
            await session.execute(
                delete(CompanyRecord).where(CompanyRecord.customer_id == customer_id, CompanyRecord.item_id.in_(removed_ids))
            )
        await session.commit()
    outcome = _outcome(processed, failed)
    if not seen and (existing or known) and not processed:
        outcome = "failed"
    warning = None
    if source == "onedrive":
        await _save_state(session, customer_id, source, state)
    if source in FILE_SOURCES and not found:
        warning = _no_files_hint(settings) if source == "drive" else _no_onedrive_hint(settings)
        if outcome == "ready":
            outcome = "partial"
    try:
        await build_source_map(session, gemini, folder_model, customer_id, source, outcome)
    except Exception:
        logger.warning("Source map failed for %s %s", customer_id, source, exc_info=True)
        await session.rollback()
    result = {
        "items": found,
        "changed": changed,
        "chunks": chunks,
        "removed": len(removed_ids),
        "processed": processed,
        "failed": failed,
        "truncated": truncated,
    }
    await _status(
        session,
        customer_id,
        source,
        outcome,
        found,
        chunks,
        len(removed_ids),
        warning,
        started,
        processed=processed,
        failed=failed,
    )
    _progress(f"{source}: done, catalog {processed}, failed {failed}")
    return result


async def _sync_item(
    session, settings, gemini, customer_id: str, source: str, entry: dict, catalog: dict, summary_model: str
) -> tuple[str, int | None]:
    """Catalog and embed one entry. Returns processed, failed or skipped, and the new chunk count if embedded."""
    if source in FILE_SOURCES:
        listing = clean(entry["listing"])
        item_id = str(listing.get("item_id") or "")
        if item_id:
            await save_listing(session, customer_id=customer_id, source=source, item=listing)
            await session.commit()
        if entry.get("unchanged") and entry["analyze"]:
            return "processed", None  # synced before with this eTag: nothing to read again
        if not entry["analyze"]:
            await mark_analysis(
                session,
                customer_id=customer_id,
                source=source,
                item_id=item_id,
                status="skipped",
                reason=str(entry.get("skip_reason") or "not selected"),
            )
            return "skipped", None
        _progress(f"{source}: opening {listing.get('name') or item_id}")
        loader = _load_onedrive_file if source == "onedrive" else _load_drive_file
        item = await asyncio.wait_for(
            asyncio.to_thread(loader, settings, entry["folder"], entry["meta"]),
            ITEM_TIMEOUT,
        )
        item = clean(item)
        item["size"] = listing.get("size")
        item["listing_mime"] = listing.get("listing_mime")
    else:
        item = clean(entry)
    item_id = str(item.get("item_id") or "")
    if item.get("unchanged"):
        return "processed", None
    if not item_id:
        return "failed", None
    if item.get("failed"):
        oversized = (
            source in FILE_SOURCES
            and _sized_by_extracted_text(str(item.get("name") or ""), str(item.get("listing_mime") or ""))
            and int(item.get("size") or 0) > CONTENT_BYTES
        )
        if oversized:
            await mark_analysis(
                session,
                customer_id=customer_id,
                source=source,
                item_id=item_id,
                status="skipped",
                reason="size",
                text_chars=len(item.get("text") or ""),
            )
            return "skipped", None
        raise RuntimeError(str(item.get("error") or "read failed"))
    text = item.get("text") or ""
    if source in FILE_SOURCES and _extracted_text_too_big(
        str(item.get("name") or ""),
        str(item.get("listing_mime") or ""),
        text,
    ):
        await mark_analysis(
            session,
            customer_id=customer_id,
            source=source,
            item_id=item_id,
            status="skipped",
            reason="size",
            text_chars=len(text),
        )
        return "skipped", None
    text = text[:MAX_TEXT_CHARS]
    if source == records.SOURCE:
        await records.store_record(session, customer_id, {**item, "text": text})
    image = item.pop("image", None)
    mime = item.pop("mime", None)
    if not isinstance(image, bytes):
        image = None
    digest = catalog_digest(text, image)
    need_catalog = catalog.get(item_id) != digest
    if item.get("skip_describe") or need_catalog:
        if item.get("skip_describe"):
            described = _plain_entry(item)
        else:
            described = await asyncio.wait_for(
                describe_item(gemini, summary_model, item, text, image, mime),
                ITEM_TIMEOUT,
            )
            if not described.get("generated"):
                if getattr(gemini, "structured_extract", None) is not None:
                    await mark_analysis(
                        session,
                        customer_id=customer_id,
                        source=source,
                        item_id=item_id,
                        status="failed",
                        reason="summary failed",
                        text_chars=len(text),
                    )
                    return "failed", None
                described = _plain_entry(item)
        await save_catalog(
            session,
            customer_id=customer_id,
            source=source,
            item=item,
            entry=described,
            content_hash=digest,
        )
    if source == "website" and not need_catalog:
        # A new lastmod with the same text is remembered, so the page is not fetched next time.
        row = await session.get(SourceItem, (customer_id, source, item_id))
        if row is not None:
            row.item_date = item.get("item_date")
    embedded = None
    if settings.semantic_search_enabled and source in EMBED_SOURCES:
        embedded = await _embed_item(session, gemini, customer_id, source, item, text)
    await mark_analysis(
        session,
        customer_id=customer_id,
        source=source,
        item_id=item_id,
        status="analyzed",
        reason="",
        text_chars=len(text),
    )
    return "processed", embedded


def _reason(exc: Exception) -> str:
    """One short line. A database error keeps the driver's message, not the statement and its values."""
    if isinstance(exc, asyncio.TimeoutError):
        return f"timed out after {ITEM_TIMEOUT}s"
    lines = str(getattr(exc, "orig", None) or exc).strip().splitlines()
    return (lines[0] if lines else type(exc).__name__)[:300]


async def _record_failure(session, customer_id: str, source: str, listed: dict, reason: str) -> None:
    item_id = str(listed.get("item_id") or "")
    if not item_id:
        return
    try:
        if await session.get(SourceItem, (customer_id, source, item_id)) is None:
            await save_listing(session, customer_id=customer_id, source=source, item=listed)
        await mark_analysis(
            session, customer_id=customer_id, source=source, item_id=item_id, status="failed", reason=reason
        )
        await session.commit()
    except Exception:
        logger.warning("Could not record the failed item %s %s %s", customer_id, source, item_id, exc_info=True)
        await session.rollback()


async def _embed_item(session: AsyncSession, gemini, customer_id: str, source: str, item: dict, text: str) -> int | None:
    """Embed one item whose text is new or changed, and return its chunk count. None means unchanged."""
    item, text = clean(item), clean_text(text)
    item_id = str(item["item_id"])
    name = str(item.get("name") or item_id)[:500]
    folder = item.get("folder")
    where = (
        KnowledgeChunk.customer_id == customer_id,
        KnowledgeChunk.source == source,
        KnowledgeChunk.item_id == item_id,
    )
    passages = split_chunks(text[:EMBED_CHARS])
    stored = await session.execute(select(KnowledgeChunk.text).where(*where).order_by(KnowledgeChunk.chunk_index))
    if list(stored.scalars().all()) == passages:
        # A rename or a move needs no new vectors, but folder limits read the chunk's folder.
        await session.execute(update(KnowledgeChunk).where(*where).values(item_name=name, folder=folder))
        return None
    pieces = []
    for passage in passages:
        vector = await asyncio.wait_for(gemini.embed(passage, task_type=DOCUMENT_TASK), ITEM_TIMEOUT)
        pieces.append((passage, vector))
    return await replace_item_chunks(
        session,
        customer_id=customer_id,
        source=source,
        item_id=item_id,
        item_name=name,
        folder=folder,
        owner_id=item.get("owner_id"),
        item_date=item.get("item_date"),
        item_type=item.get("item_type"),
        author=item.get("author"),
        pieces=pieces,
    )


async def backfill_embeddings(session: AsyncSession, settings: Settings, gemini: GeminiClient, customer_id: str) -> dict:
    """Embed already-synced website and Drive items that have no chunks. The text is read from the source again."""
    sources = await customer_source_names(session, customer_id)
    if sources is None:
        return {"error": "Company not found."}
    if not settings.semantic_search_enabled:
        return {"error": "Semantic search is switched off."}
    company = await load_company(session, settings, customer_id)
    bound = overlay(settings, company)
    token = current_company.set(company)
    report: dict[str, dict] = {}
    try:
        for source in EMBED_SOURCES:
            if source in sources:
                with sync_cost.metered():
                    try:
                        report[source] = await _backfill_source(session, bound, gemini, customer_id, source)
                    finally:
                        await sync_cost.save(session, customer_id, source)
    finally:
        await flush_connection_events(session, bound)
        current_company.reset(token)
    return {"customer_id": customer_id, "sources": report}


async def _backfill_source(session, settings, gemini, customer_id: str, source: str) -> dict:
    synced = await session.execute(
        select(SourceItem.item_id).where(
            SourceItem.customer_id == customer_id,
            SourceItem.source == source,
            SourceItem.content_hash.is_not(None),
        )
    )
    chunked = await session.execute(
        select(KnowledgeChunk.item_id).where(KnowledgeChunk.customer_id == customer_id, KnowledgeChunk.source == source)
    )
    missing = set(synced.scalars().all()) - set(chunked.scalars().all())
    result = {"missing": len(missing), "items": 0, "chunks": 0, "failed": 0}
    if not missing:
        return result
    try:
        if source in FILE_SOURCES:
            if source == "onedrive":
                entries, _truncated, _state, chosen = await asyncio.to_thread(_onedrive_plan, settings, {})
            else:
                entries, _truncated = await asyncio.to_thread(_drive_plan, settings)
                chosen = {str(folder_id): name for name, folder_id in settings.drive_folders.items() if folder_id}
            _select_reads(entries, chosen, set())
            entries = [entry for entry in entries if entry["analyze"] and str(entry["listing"].get("item_id")) in missing]
        else:
            collected = await _collect(settings, source, session, customer_id, incremental=False)
            entries = [item for item in collected if item["item_id"] in missing]
    except Exception as exc:
        result["error"] = str(exc)
        return result
    for entry in entries:
        try:
            item = entry
            if source in FILE_SOURCES:
                item = await asyncio.wait_for(
                    asyncio.to_thread(_load_onedrive_file if source == "onedrive" else _load_drive_file, settings, entry["folder"], entry["meta"]),
                    ITEM_TIMEOUT,
                )
                if item.get("failed"):
                    raise RuntimeError(item.get("error") or "read failed")
            text = item.get("text") or ""
            if source in FILE_SOURCES and _extracted_text_too_big(
                str(item.get("name") or ""), str(entry["meta"].get("mimeType") or ""), text
            ):
                continue
            embedded = await _embed_item(session, gemini, customer_id, source, item, text)
            await session.commit()
            if embedded:
                result["items"] += 1
                result["chunks"] += embedded
                _progress(f"{source}: embedded {item.get('name')} ({embedded} chunks)")
        except Exception as exc:
            logger.warning("Backfill failed customer=%s source=%s: %s", customer_id, source, exc)
            await session.rollback()
            result["failed"] += 1
        await sync_cost.save(session, customer_id, source)
    return result


async def _collect(
    settings: Settings, source: str, session: AsyncSession, customer_id: str, *, incremental: bool = True
) -> list[dict]:
    if source == "email":
        return await asyncio.to_thread(_collect_email, settings)
    if source == "website":
        return await _collect_website(settings, session, customer_id, incremental)
    if source == "uploads":
        return await _collect_uploads(session, customer_id)
    if source == records.SOURCE:
        company = current_company.get()
        return await records.collect_company(settings, company)
    if source == "gmail":
        return await asyncio.to_thread(_collect_gmail, settings)
    if source == "google_calendar":
        return await asyncio.to_thread(_collect_google_calendar, settings)
    if source == "outlook_mail":
        return await asyncio.to_thread(_collect_outlook_mail, settings)
    if source == "outlook_calendar":
        return await asyncio.to_thread(_collect_outlook_calendar, settings)
    return []


def _close(client) -> None:
    """Release a Google client's connections. Test doubles have nothing to release."""
    close = getattr(client, "close", None)
    if close is not None:
        close()


def _drive_plan(settings: Settings) -> tuple[list[dict], bool]:
    """List the limited folders, or without limits the account's newest files."""
    client = GoogleDriveClient(settings)
    if not client.configured():
        raise RuntimeError("Drive is not configured")
    chosen = {str(folder_id): name for name, folder_id in settings.drive_folders.items() if folder_id}
    try:
        if drive_scope_of(settings) == "selected":
            return _plan_folders(client, chosen)
        return _plan_account(client)
    finally:
        _close(client)


def _onedrive_plan(settings: Settings, state: dict) -> tuple[list[dict], bool, dict, dict[str, str]]:
    records, truncated, state, chosen = onedrive_plan.plan(settings, state)
    entries = []
    for record in records:
        entry = _planned(record["meta"], record["folder"])
        entry["track"] = (record["key"], record["etag"])
        entry["unchanged"] = record["unchanged"]
        entries.append(entry)
    return entries, truncated, state, chosen


async def _save_state(session: AsyncSession, customer_id: str, source: str, state: dict) -> None:
    row = await session.get(SourceSync, (customer_id, source))
    if row is not None:
        row.delta_state = json.dumps(state, separators=(",", ":"))
        await session.commit()


def _no_onedrive_hint(settings: Settings) -> str:
    if settings.microsoft_folders:
        return "No files found in the limited OneDrive folders. Check the folder ids under Advanced: OneDrive folder limits."
    return "Microsoft returned no files for this account. Check that the connected Microsoft account is the one that holds the files."


def _plan_account(client: GoogleDriveClient) -> tuple[list[dict], bool]:
    """Every file the account can see, newest first, up to ACCOUNT_FILE_LIMIT."""
    files, truncated = _list_files(client, f"trashed = false and mimeType != '{FOLDER_MIME}'", ACCOUNT_FILE_LIMIT)
    if not files:
        return [], truncated
    folders, _more = _list_files(client, f"trashed = false and mimeType = '{FOLDER_MIME}'", FOLDER_LIST_LIMIT)
    names = {str(meta.get("id")): str(meta.get("name") or "") for meta in folders}
    plan = []
    for meta in files:
        parents = meta.get("parents") or []
        plan.append(_planned(meta, (names.get(str(parents[0])) if parents else "") or "My Drive"))
    return plan, truncated


def _plan_folders(client: GoogleDriveClient, targets: dict[str, str]) -> tuple[list[dict], bool]:
    plan = []
    truncated = False
    for folder_id, folder in targets.items():
        files, more = _list_children(client, folder_id)
        truncated = truncated or more
        for meta in files:
            plan.append(_planned(meta, folder))
    return plan, truncated


def _planned(meta: dict, folder: str) -> dict:
    name = meta.get("name") or meta.get("id") or ""
    mime = meta.get("mimeType") or ""
    size = _file_size(meta)
    listing = {
        "item_id": meta.get("id"),
        "name": name or meta.get("id"),
        "folder": folder,
        "path": folder,
        "item_date": (meta.get("modifiedTime") or "")[:10] or None,
        "item_type": _listing_type(name, mime),
        "listing_mime": mime,
        "size": size,
    }
    return {
        "listing": listing,
        "analyze": False,
        "folder": folder,
        "meta": meta,
    }


def _list_children(client: GoogleDriveClient, folder_id: str) -> tuple[list[dict], bool]:
    query = f"'{folder_id}' in parents and trashed = false and mimeType != '{FOLDER_MIME}'"
    return _list_files(client, query, FOLDER_LIST_LIMIT)


def _list_files(client: GoogleDriveClient, query: str, limit: int) -> tuple[list[dict], bool]:
    """Follow result pages, newest first. The flag says that more matched than the limit."""
    files: list[dict] = []
    token = None
    while len(files) < limit:
        page, token = client.query_page(query, min(100, limit - len(files)), token, order_by="modifiedTime desc")
        files.extend(page)
        # Drive may return an empty page that still has a next one.
        if not token:
            # A partial answer counts as truncated, so files it left out are not removed.
            return files, getattr(client, "incomplete", False)
    return files[:limit], True


def _no_files_hint(settings: Settings) -> str:
    if drive_scope_of(settings) == "selected":
        return (
            "No files found in the limited Drive folders. Check the folder IDs under "
            "Advanced: Drive folder limits, or save {} to sync the whole account."
        )
    return (
        "Google returned no files for this account. Check that the connected Google account "
        "is the one that holds the files, then reconnect Google if needed."
    )


def _file_size(meta: dict) -> int | None:
    raw = meta.get("size")
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _is_document(name: str, mime: str) -> bool:
    if mime in DOCUMENT_MIMES or mime.startswith("text/"):
        return True
    lowered = name.lower()
    return lowered.endswith((".pdf", ".txt", ".csv", ".md", ".docx", ".xlsx", ".pptx", ".ipynb")) or mime in {
        "application/vnd.google.colaboratory",
        "application/x-ipynb+json",
    }


def _sized_by_extracted_text(name: str, mime: str) -> bool:
    """Word and PDF are judged on the extracted text, not the file bytes."""
    lowered = (name or "").lower()
    kind = mime or ""
    return kind == "application/pdf" or lowered.endswith(".pdf") or lowered.endswith(".docx") or "wordprocessingml" in kind


def _extracted_text_too_big(name: str, mime: str, text: str) -> bool:
    if not _sized_by_extracted_text(name, mime):
        return False
    return len((text or "").encode("utf-8")) > CONTENT_BYTES


def _select_reads(plan: list[dict], chosen: dict[str, str], done: set[str]) -> None:
    """Open every in-scope document for a summary. Media and files over the size caps stay name-only.

    Word and PDF are opened up to MAX_FILE_BYTES. Their lower cap is the extracted text.
    """
    del done
    for entry in plan:
        meta = entry["meta"]
        name = str(meta.get("name") or "")
        mime = str(meta.get("mimeType") or "")
        size = _file_size(meta)
        parents = [str(item) for item in (meta.get("parents") or []) if item]
        entry["analyze"] = False
        if mime.startswith(MEDIA_PREFIXES) or not _is_document(name, mime):
            entry["skip_reason"] = "type"
            continue
        if size is not None and (size > MAX_FILE_BYTES or (size > CONTENT_BYTES and not _sized_by_extracted_text(name, mime))):
            entry["skip_reason"] = "size"
            continue
        if chosen and not any(parent in chosen for parent in parents):
            entry["skip_reason"] = "folder"
            continue
        entry["analyze"] = True
        entry["skip_reason"] = ""


def _outcome(processed: int, failed: int) -> str:
    if failed and not processed:
        return "failed"
    if failed:
        return "partial"
    return "ready"


def format_stamp(value: str | None) -> str:
    """A fixed date, 2026-11-29 15:00. An ISO date is kept. A mail header is parsed."""
    raw = " ".join(str(value or "").split())
    if not raw:
        return ""
    if len(raw) >= 10 and raw[4] == "-" and raw[7] == "-":
        return raw[:16]
    try:
        return parsedate_to_datetime(raw).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, IndexError, OverflowError):
        return ""


def _plain_entry(item: dict) -> dict:
    """A real preview for mail. A title for everything else. Never reuse the subject as the mail summary."""
    subject = " ".join(str(item.get("name") or "").split())
    snippet = " ".join(str(item.get("snippet") or "").split())
    if item.get("item_type") in {"email", "message"}:
        summary = snippet[:500] if snippet and snippet.lower() != subject.lower() else ""
    else:
        summary = subject[:200]
    author = " ".join(str(item.get("author") or "").split())[:80]
    return {
        "summary": summary,
        "doc_type": item.get("item_type") or "other",
        "entities": {"organizations": [], "people": [author] if author else [], "numbers": []},
        "key_dates": {},
        "generated": True,
    }


def _listing_type(name: str, mime: str) -> str:
    kind = _kind(name, mime)
    if kind:
        return kind
    if mime.startswith("image/"):
        return "photo"
    if "presentation" in mime or name.lower().endswith(".pptx"):
        return "slides"
    return "other"


def _load_drive_file(settings: Settings, folder: str, meta: dict) -> dict:
    """Download one file. A failed download stays in the source so the next sync retries it."""
    client = GoogleDriveClient(settings)
    client.max_download_bytes = MAX_FILE_BYTES
    try:
        return _read_file(folder, meta, lambda: client.download(meta["id"], meta.get("mimeType") or ""))
    finally:
        _close(client)


def _load_onedrive_file(settings: Settings, folder: str, meta: dict) -> dict:
    client = MicrosoftDriveClient(settings)
    client.max_download_bytes = MAX_FILE_BYTES
    return _read_file(folder, meta, lambda: client.download(meta["_drive"], meta["_item"]))


def _read_file(folder: str, meta: dict, download) -> dict:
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
    if meta.get("owner"):
        item["author"] = meta["owner"]
    try:
        data = download()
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


async def _collect_website(settings: Settings, session: AsyncSession, customer_id: str, incremental: bool) -> list[dict]:
    base = settings.company_website_url.strip()
    if not base or not urlparse(base).scheme:
        raise RuntimeError("This company's website is not configured.")
    known = await _known_pages(session, settings, customer_id) if incremental else {}
    result = await crawl(base, await website_page_limit(session, customer_id), known=known)
    row = await session.get(SourceSync, (customer_id, "website"))
    if row is not None:
        row.sitemap_pages = result.listed
        await session.commit()
    if not result.pages:
        # A website with nothing read must show a warning, never "ready".
        raise RuntimeError(result.reason)
    items = []
    for page in result.pages:
        item = {
            "item_id": page.url,
            "name": page.url,
            "text": page.text,
            "path": urlparse(page.url).path or "/",
            "item_type": "web_page",
            "item_date": page.lastmod or None,
        }
        if page.unchanged:
            item["unchanged"] = True
        if page.error:
            item.update(failed=True, error=page.error)
        items.append(item)
    return items


async def _known_pages(session: AsyncSession, settings: Settings, customer_id: str) -> dict[str, Known]:
    result = await session.execute(
        select(SourceItem).where(SourceItem.customer_id == customer_id, SourceItem.source == "website")
    )
    rows = result.scalars().all()
    embedded = None
    if settings.semantic_search_enabled:
        chunked = await session.execute(
            select(KnowledgeChunk.item_id).where(
                KnowledgeChunk.customer_id == customer_id, KnowledgeChunk.source == "website"
            )
        )
        embedded = set(chunked.scalars().all())
    return {
        row.item_id: Known(
            lastmod=row.item_date or "",
            digest=row.content_hash or "",
            complete=bool(row.content_hash)
            and row.analysis_status == "analyzed"
            and (embedded is None or row.item_id in embedded),
        )
        for row in rows
    }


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
    try:
        _progress(f"gmail: listing the newest {GMAIL_LIMIT} messages")
        rows, _token = client.search("", None, None, None, None, GMAIL_LIMIT, None)
        _progress(f"gmail: listed {len(rows)} messages")
        items = []
        total = len(rows)
        for index, row in enumerate(rows, start=1):
            if index == 1 or index == total or index % 10 == 0:
                _progress(f"gmail: reading message {index}/{total}")
            message = client.read(row["id"])
            text = message.get("body") or ""
            if message.get("attachments"):
                try:
                    found = client.attachment_texts(row["id"], message["attachments"])
                except Exception as exc:  # the message is still indexed without its attachments
                    logger.warning("Gmail attachments skipped for %s: %s", row["id"], type(exc).__name__)
                    found = []
                for name, extracted in found:
                    text += f"\n\nAttachment: {name}\n{extracted}"
            items.append(
                {
                    "item_id": row["id"],
                    "name": message.get("subject") or row["id"],
                    "text": text,
                    "path": "INBOX",
                    "item_type": "email",
                    "item_date": format_stamp(message.get("date")) or None,
                    "author": message.get("from"),
                    "snippet": row.get("snippet") or message.get("snippet") or "",
                    "skip_describe": True,
                }
            )
    finally:
        _close(client)
    return items


def _collect_google_calendar(settings: Settings) -> list[dict]:
    from app.connectors.google_calendar import FUTURE_DAYS, PAST_DAYS, CalendarClient

    client = CalendarClient(settings)
    if not client.configured():
        raise RuntimeError("Google Calendar is not configured")
    try:
        _progress("google_calendar: listing events")
        try:
            zone = ZoneInfo((settings.timezone or "").strip() or "UTC")
        except Exception:
            zone = ZoneInfo("UTC")
        today = datetime.now(zone).date()
        start = (today - timedelta(days=PAST_DAYS)).isoformat()
        end = (today + timedelta(days=FUTURE_DAYS)).isoformat()
        rows = client.events_between(start, end, "primary")
    finally:
        _close(client)
    upcoming = sorted((row for row in rows if (row.get("date") or "") >= today.isoformat()), key=lambda row: row.get("date") or "")
    past = sorted((row for row in rows if (row.get("date") or "") < today.isoformat()), key=lambda row: row.get("date") or "", reverse=True)
    chosen = (upcoming + past)[:READ_LIMIT]
    return [
        {
            "item_id": row["id"],
            "name": row.get("name") or row["id"],
            "text": row.get("text") or "",
            "path": "primary",
            "item_type": "event",
            "item_date": row.get("date") or None,
            "author": row.get("author"),
            "skip_describe": True,
        }
        for row in chosen
    ]


def _collect_outlook_mail(settings: Settings) -> list[dict]:
    from app.connectors.microsoft_graph import GraphClient

    client = GraphClient(settings)
    if not client.configured():
        raise RuntimeError("Outlook mail is not configured")
    rows, _next = client.messages("", None, None, None, MAIL_LIMIT)
    items = []
    for row in rows:
        message = client.read_message(row["id"])
        text = message.get("body") or ""
        if message.get("attachments"):
            try:
                found = client.attachment_texts(row["id"])
            except Exception as exc:  # the message is still indexed without its attachments
                logger.warning("Outlook attachments skipped for %s: %s", row["id"], type(exc).__name__)
                found = []
            for name, extracted in found:
                text += f"\n\nAttachment: {name}\n{extracted}"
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
    rows, _next = client.events("", None, None, MAIL_LIMIT)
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


_file_text = file_text


async def _hashes(session: AsyncSession, customer_id: str, source: str) -> dict[str, str]:
    result = await session.execute(
        select(IndexedItem).where(IndexedItem.customer_id == customer_id, IndexedItem.source == source)
    )
    return {row.item_id: row.content_hash for row in result.scalars().all()}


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
    row.error = clean_text(error) if error else error
    row.started_at = started
    row.finished_at = utcnow() if finish else None
    if not finish:
        # A long sync keeps its job lock fresh, so it is not taken for a dead worker's.
        await session.execute(
            update(Job)
            .where(Job.customer_id == customer_id, Job.kind == SYNC_KNOWLEDGE, Job.status == "running")
            .values(locked_at=utcnow())
        )
    await session.commit()


async def sync_all(session: AsyncSession, settings: Settings, gemini: GeminiClient) -> None:
    from app.db.models import Customer

    result = await session.execute(select(Customer.id))
    for customer_id in result.scalars().all():
        await sync_customer(session, settings, gemini, customer_id)
