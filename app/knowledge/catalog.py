"""File catalog and the compact source map agents see before they call a tool.

Each changed item gets one structured Gemini reading. The map built at the end
of a sync is what the system instruction summarizes. The rendered section is
cached until that map's updated time changes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections import Counter

from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.companies import drive_folders_are_limited
from app.config import Settings
from app.core.types import AgentConfig
from app.db.models import CustomerConnection, KnowledgeChunk, SourceItem, SourceMap, SourceSync, UploadedItem, utcnow
from app.knowledge.sanitize import clean, clean_text

logger = logging.getLogger(__name__)

DOC_TYPES = (
    "invoice",
    "contract",
    "quote",
    "receipt",
    "report",
    "letter",
    "policy",
    "spreadsheet",
    "photo",
    "other",
    "unknown",
)
PREVIEW_CHARS = 3000
CHAR_BUDGET = 6000
SHORT_LABELS = {
    "drive": "Drive",
    "email": "Email",
    "website": "Website",
    "uploads": "Uploads",
    "gmail": "Gmail",
    "google_calendar": "Google Calendar",
    "outlook_mail": "Outlook",
    "outlook_calendar": "Outlook Calendar",
    "onedrive": "OneDrive",
    "company_records": "Company records",
}
TOOL_PHRASE = {
    "drive": "Drive tools",
    "email": "email tools",
    "website": "website tools",
    "uploads": "upload tools",
    "gmail": "Gmail tools",
    "google_calendar": "calendar tools",
    "outlook_mail": "Outlook mail tools",
    "outlook_calendar": "calendar tools",
    "onedrive": "OneDrive tools",
    "company_records": "company record tools",
}
MAIL_SOURCES = {"email", "gmail", "outlook_mail"}
EVENT_SOURCES = {"google_calendar", "outlook_calendar"}
PLATFORM_OF = {
    "drive": "google",
    "gmail": "google",
    "google_calendar": "google",
    "outlook_mail": "microsoft",
    "outlook_calendar": "microsoft",
    "onedrive": "microsoft",
}
RECENT_LIMIT = 5

_CACHE: dict[tuple, str] = {}
_CACHE_LIMIT = 200


class CatalogEntry(BaseModel):
    summary: str = ""
    doc_type: str = "unknown"
    organizations: list[str] = Field(default_factory=list)
    people: list[str] = Field(default_factory=list)
    document_numbers: list[str] = Field(default_factory=list)
    issue_date: str = ""
    due_date: str = ""
    start_date: str = ""
    end_date: str = ""


class FolderLine(BaseModel):
    description: str = ""


def item_path(item: dict) -> str:
    return str(item.get("path") or item.get("folder") or item.get("parent") or "")


def unknown_entry() -> dict:
    return {
        "summary": "",
        "doc_type": "unknown",
        "entities": {"organizations": [], "people": [], "numbers": []},
        "key_dates": {},
        "generated": False,
    }


def catalog_digest(text: str, image: bytes | None) -> str:
    if (text or "").strip():
        raw = text.encode()
    elif image:
        raw = image
    else:
        raw = b""
    return hashlib.sha256(raw).hexdigest()


async def catalog_hashes(session: AsyncSession, customer_id: str, source: str) -> dict[str, str | None]:
    result = await session.execute(
        select(SourceItem).where(SourceItem.customer_id == customer_id, SourceItem.source == source)
    )
    return {row.item_id: row.content_hash for row in result.scalars().all()}


async def known_item_ids(session: AsyncSession, customer_id: str, source: str) -> set[str]:
    result = await session.execute(
        select(SourceItem.item_id).where(SourceItem.customer_id == customer_id, SourceItem.source == source)
    )
    return set(result.scalars().all())


async def delete_catalog(session: AsyncSession, customer_id: str, source: str, item_ids: list[str]) -> None:
    if not item_ids:
        return
    await session.execute(
        delete(SourceItem).where(
            SourceItem.customer_id == customer_id,
            SourceItem.source == source,
            SourceItem.item_id.in_(item_ids),
        )
    )


async def describe_item(gemini, model: str, item: dict, text: str, image: bytes | None, mime: str | None) -> dict:
    """One fast structured read. Missing Gemini, or a failed call, becomes unknown."""
    preview = (text or "")[:PREVIEW_CHARS]
    if not preview.strip() and not image:
        return unknown_entry()
    extract = getattr(gemini, "structured_extract", None)
    if extract is None:
        return unknown_entry()
    prompt = (
        f"Name: {item.get('name') or ''}\n"
        f"Path: {item_path(item)}\n\n"
        "What is this file? summary is one or two sentences on what the file is. "
        "doc_type is one of invoice, contract, quote, receipt, report, letter, policy, "
        "spreadsheet, photo, other, unknown. "
        "List organizations, people, and document numbers that are actually written. "
        "Put issue, due, start, and end dates in YYYY-MM-DD when the file states them, otherwise leave them empty.\n\n"
        f"Text:\n{preview or '(see the attached file)'}"
    )
    try:
        raw = await extract(
            model=model,
            prompt=prompt,
            schema=CatalogEntry,
            data=image if image and mime else None,
            mime_type=mime if image and mime else None,
        )
    except Exception:
        logger.warning("Catalog read failed for %s", item.get("item_id"), exc_info=True)
        return unknown_entry()
    return _normalize(raw if isinstance(raw, dict) else {})


def _normalize(raw: dict) -> dict:
    doc_type = str(raw.get("doc_type") or "unknown").strip().lower()
    if doc_type not in DOC_TYPES:
        doc_type = "other" if doc_type else "unknown"
    entities = {
        "organizations": _names(raw.get("organizations")),
        "people": _names(raw.get("people")),
        "numbers": _names(raw.get("document_numbers")),
    }
    dates = {}
    for key, field in (("issue", "issue_date"), ("due", "due_date"), ("start", "start_date"), ("end", "end_date")):
        value = str(raw.get(field) or "").strip()[:40]
        if value:
            dates[key] = value
    summary = " ".join(str(raw.get("summary") or "").split())[:500]
    return {
        "summary": summary,
        "doc_type": doc_type,
        "entities": entities,
        "key_dates": dates,
        "generated": True,
    }


def _names(value) -> list[str]:
    if not isinstance(value, list):
        return []
    names: list[str] = []
    for item in value:
        text = str(item or "").strip()[:80]
        if text and text not in names:
            names.append(text)
        if len(names) >= 12:
            break
    return names


async def save_listing(
    session: AsyncSession,
    *,
    customer_id: str,
    source: str,
    item: dict,
) -> None:
    """Store name, folder, type, size, and date from a listing. Does not read the file."""
    item = clean(item)
    item_id = str(item["item_id"])
    row = await session.get(SourceItem, (customer_id, source, item_id))
    if row is None:
        row = SourceItem(customer_id=customer_id, source=source, item_id=item_id, summary="", doc_type="other")
        row.entities = {"organizations": [], "people": [], "numbers": []}
        row.key_dates = {}
        session.add(row)
    row.name = str(item.get("name") or item_id)[:500]
    row.path = item_path(item)[:500]
    row.item_date = item.get("item_date")
    row.owner_id = item.get("owner_id")
    if item.get("listing_mime"):
        row.mime_type = str(item["listing_mime"])[:200]
    if "size" in item:
        row.size_bytes = item.get("size")
    if not row.content_hash:
        row.doc_type = str(item.get("item_type") or "other")[:32]
    row.updated_at = utcnow()
    flag_modified(row, "entities")
    flag_modified(row, "key_dates")


async def save_catalog(
    session: AsyncSession,
    *,
    customer_id: str,
    source: str,
    item: dict,
    entry: dict,
    content_hash: str | None,
) -> None:
    item, entry = clean(item), clean(entry)
    item_id = str(item["item_id"])
    row = await session.get(SourceItem, (customer_id, source, item_id))
    if row is None:
        row = SourceItem(customer_id=customer_id, source=source, item_id=item_id)
        session.add(row)
    row.name = str(item.get("name") or item_id)[:500]
    row.path = item_path(item)[:500]
    row.summary = entry.get("summary") or ""
    row.doc_type = entry.get("doc_type") or "unknown"
    row.entities = entry.get("entities") or {"organizations": [], "people": [], "numbers": []}
    row.key_dates = entry.get("key_dates") or {}
    row.owner_id = item.get("owner_id") or item.get("author")
    row.item_date = item.get("item_date")
    if item.get("listing_mime"):
        row.mime_type = str(item["listing_mime"])[:200]
    if "size" in item:
        row.size_bytes = item.get("size")
    row.content_hash = content_hash
    row.text_chars = len(item.get("text") or "")
    row.analysis_status = "analyzed"
    row.analysis_reason = ""
    row.updated_at = utcnow()
    flag_modified(row, "entities")
    flag_modified(row, "key_dates")
    await session.commit()


async def mark_analysis(
    session: AsyncSession,
    *,
    customer_id: str,
    source: str,
    item_id: str,
    status: str,
    reason: str,
    text_chars: int | None = None,
) -> None:
    """Record whether a catalog item was analyzed, skipped, or failed."""
    item_id, reason = clean_text(item_id), clean_text(reason)
    if not item_id:
        return
    row = await session.get(SourceItem, (customer_id, source, item_id))
    if row is None:
        return
    row.analysis_status = status
    row.analysis_reason = reason[:500]
    if text_chars is not None:
        row.text_chars = text_chars
    row.updated_at = utcnow()


async def build_source_map(session: AsyncSession, gemini, model: str, customer_id: str, source: str, status: str) -> None:
    """Folder tree to depth 2, common entities, and the 10 newest items."""
    result = await session.execute(
        select(SourceItem).where(SourceItem.customer_id == customer_id, SourceItem.source == source)
    )
    rows = list(result.scalars().all())
    stored = await session.get(SourceMap, (customer_id, source))
    previous = {}
    if stored is not None and isinstance(stored.body, dict):
        for folder in stored.body.get("folders") or []:
            previous[folder.get("path")] = folder
    folders = await _folders(gemini, model, rows, previous)
    body = {
        "folders": folders,
        "entities": _entities(rows),
        "recent": _recent(rows, 10),
        "status": status,
    }
    body = clean(body)
    if stored is None:
        stored = SourceMap(customer_id=customer_id, source=source, body=body, updated_at=utcnow())
        session.add(stored)
    else:
        stored.body = body
        stored.updated_at = utcnow()
        flag_modified(stored, "body")
    await session.commit()


async def _folders(gemini, model: str, rows: list[SourceItem], previous: dict) -> list[dict]:
    grouped: dict[str, list[SourceItem]] = {}
    for row in rows:
        for key in _folder_keys(row.path):
            grouped.setdefault(key, []).append(row)
    extract = getattr(gemini, "structured_extract", None)
    can_describe = extract is not None
    folders = []
    for path in sorted(grouped, key=lambda value: (value.count("/"), value)):
        members = grouped[path]
        summaries = [row.summary for row in members if row.summary]
        types = dict(Counter(row.doc_type or "unknown" for row in members))
        days = sorted(_day for row in members for _day in _days(row))
        signature = hashlib.sha256(
            json.dumps({"summaries": sorted(summaries), "count": len(members), "types": types}, sort_keys=True).encode()
        ).hexdigest()
        prior = previous.get(path) or {}
        description = prior.get("description") or ""
        if signature != prior.get("signature") and summaries and can_describe:
            written = await _folder_line(extract, model, path, summaries[:30])
            if written is None:
                can_describe = False
            else:
                description = written
        folders.append(
            {
                "path": path,
                "depth": 2 if "/" in path else 1,
                "count": len(members),
                "doc_types": types,
                "date_from": days[0] if days else "",
                "date_to": days[-1] if days else "",
                "description": description,
                "signature": signature,
            }
        )
    return folders


async def _folder_line(extract, model: str, path: str, summaries: list[str]) -> str | None:
    prompt = (
        f"Folder: {path}\n"
        "File summaries:\n- "
        + "\n- ".join(summaries)
        + "\n\nWrite one short sentence describing what this folder contains."
    )
    try:
        raw = await extract(model=model, prompt=prompt, schema=FolderLine)
    except Exception:
        logger.warning("Folder description failed for %s", path, exc_info=True)
        return None
    if not isinstance(raw, dict):
        return ""
    return " ".join(str(raw.get("description") or "").split())[:240]


def _folder_keys(path: str) -> list[str]:
    parts = [part for part in (path or "").replace("\\", "/").split("/") if part]
    if not parts:
        return ["(root)"]
    keys = [parts[0]]
    if len(parts) > 1:
        keys.append(f"{parts[0]}/{parts[1]}")
    return keys


def _days(row: SourceItem) -> list[str]:
    found = []
    if row.item_date and len(row.item_date) >= 10 and row.item_date[4:5] == "-":
        found.append(row.item_date[:10])
    for value in (row.key_dates or {}).values():
        if isinstance(value, str) and len(value) >= 10 and value[4:5] == "-":
            found.append(value[:10])
    return found


def _entities(rows: list[SourceItem]) -> list[dict]:
    counts: Counter[tuple[str, str]] = Counter()
    for row in rows:
        entities = row.entities or {}
        for name in entities.get("organizations") or []:
            counts[(str(name), "organization")] += 1
        for name in entities.get("people") or []:
            counts[(str(name), "person")] += 1
        for number in entities.get("numbers") or []:
            match = re.match(r"[A-Za-z]+", str(number))
            label = match.group(0).upper() if match else str(number)
            if label:
                counts[(label, "series")] += 1
    return [{"name": name, "kind": kind, "count": count} for (name, kind), count in counts.most_common(8)]


def _recent(rows: list[SourceItem], limit: int) -> list[dict]:
    ordered = sorted(rows, key=lambda row: row.updated_at or utcnow(), reverse=True)
    items = []
    for row in ordered[:limit]:
        items.append(
            {
                "item_id": row.item_id,
                "name": row.name,
                "path": row.path,
                "doc_type": row.doc_type,
                "summary": row.summary,
                "updated_at": row.updated_at.isoformat() if row.updated_at else "",
            }
        )
    return items


async def sources_section(
    session: AsyncSession,
    *,
    agent: AgentConfig,
    customer_id: str,
    sources: list[str],
    context: dict | None,
) -> str:
    """Compact 'Your data sources' text, filtered by folder limits and buyer scope."""
    if not sources:
        return ""
    buyer = ""
    if agent.permissions.enforce_customer_scope:
        buyer = str((context or {}).get("customer_id") or "").strip()
    parts = []
    for source in sources:
        parts.append(
            await _source_section(
                session,
                agent=agent,
                customer_id=customer_id,
                source=source,
                buyer=buyer,
            )
        )
    body = "\n\n".join(part for part in parts if part)
    if not body:
        return ""
    return _fit(f"Your data sources\n\n{body}")


async def _source_section(session, *, agent: AgentConfig, customer_id: str, source: str, buyer: str) -> str:
    sync = await session.get(SourceSync, (customer_id, source))
    stored = await session.get(SourceMap, (customer_id, source))
    status = sync.status if sync else "idle"
    updated = stored.updated_at.isoformat() if stored is not None and stored.updated_at else ""
    folders = tuple(agent.permissions.drive_folders)
    limited = drive_folders_are_limited()
    access = await _access(session, customer_id, source)
    key = (customer_id, agent.name, source, status, access, sync.items if sync else 0, sync.processed if sync else 0, sync.failed if sync else 0, updated, folders, limited, buyer, tuple(agent.permissions.record_folders or ()))
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    text = await _render_source(session, agent, customer_id, source, buyer, sync, stored, access)
    if len(_CACHE) >= _CACHE_LIMIT:
        _CACHE.clear()
    _CACHE[key] = text
    return text


async def _access(session, customer_id: str, source: str) -> str:
    """Connected means the live tools can be called. Index status is separate."""
    platform = PLATFORM_OF.get(source)
    if platform is None:
        return "connected"
    row = await session.get(CustomerConnection, (customer_id, platform))
    if row is not None and row.status == "needs_reconnect":
        return "unavailable"
    return "connected"


async def _render_source(session, agent, customer_id, source, buyer, sync: SourceSync | None, stored: SourceMap | None, access: str) -> str:
    label = SHORT_LABELS.get(source, source)
    status = sync.status if sync else "idle"
    if access == "unavailable":
        return f"{label}: unavailable."
    if status == "running":
        restricted = source == "company_records" and agent.permissions.record_folders is not None
        found = sync.items if sync and not restricted else 0  # the counts cover every catalog
        processed = sync.processed if sync else 0
        if status == "running" and found:
            return (
                f"{label}: connected; indexing in progress ({processed:,} of {found:,} files). "
                "Use this source's tools for a current list."
            )
        return f"{label}: connected; indexing in progress. Use this source's tools for a current list."
    rows = await _visible_rows(session, agent, customer_id, source, buyer)
    if not rows:
        phrase = TOOL_PHRASE.get(source, f"{label} tools")
        return f"{label}: connected; use the {phrase} (not indexed for meaning search)."
    noun = "messages" if source in MAIL_SOURCES else "events" if source in EVENT_SOURCES else "files"
    coverage = await _coverage(session, customer_id, source, rows)
    lines = [
        (
            f"{label}: connected. Catalog: {coverage['catalog']:,} {noun}. "
            f"Content analyzed: {coverage['analyzed']:,}. "
            f"Embedded: {coverage['embedded']:,} items, {coverage['chunks']:,} chunks."
        )
    ]
    descriptions = {}
    if source not in MAIL_SOURCES | EVENT_SOURCES and stored is not None and isinstance(stored.body, dict) and not buyer:
        for folder in stored.body.get("folders") or []:
            descriptions[folder.get("path")] = folder.get("description") or ""
    grouped = _group(rows, descriptions)
    for folder in grouped["folders"]:
        lines.append(_folder_text(folder))
    lines.append("  Recent, as of the last sync:")
    for row in _newest(rows, RECENT_LIMIT):
        lines.append(_recent_line(row, source))
    return _with_refresh_note("\n".join(lines), status)


async def source_coverage(session: AsyncSession, customer_id: str, source: str) -> dict[str, int]:
    result = await session.execute(
        select(SourceItem).where(SourceItem.customer_id == customer_id, SourceItem.source == source)
    )
    return await _coverage(session, customer_id, source, list(result.scalars().all()))


async def _coverage(session: AsyncSession, customer_id: str, source: str, rows: list[SourceItem]) -> dict[str, int]:
    analyzed = sum(1 for row in rows if (row.content_hash or "").strip())
    ids = [row.item_id for row in rows]
    chunks = 0
    embedded = 0
    if ids:
        found = list(
            (
                await session.execute(
                    select(KnowledgeChunk.item_id).where(
                        KnowledgeChunk.customer_id == customer_id,
                        KnowledgeChunk.source == source,
                        KnowledgeChunk.item_id.in_(ids),
                    )
                )
            ).scalars()
        )
        chunks = len(found)
        embedded = len(set(found))
    return {"catalog": len(rows), "analyzed": analyzed, "embedded": embedded, "chunks": chunks}


def _newest(rows: list[SourceItem], limit: int) -> list[SourceItem]:
    def key(row: SourceItem) -> str:
        if row.item_date:
            return row.item_date
        if row.updated_at is not None:
            return row.updated_at.isoformat()
        return ""

    return sorted(rows, key=key, reverse=True)[:limit]


def _show_date(value: str | None) -> str:
    raw = " ".join(str(value or "").split())
    if not raw:
        return ""
    if len(raw) >= 10 and raw[4] == "-" and raw[7] == "-":
        return raw[:16]
    try:
        from email.utils import parsedate_to_datetime

        return parsedate_to_datetime(raw).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, IndexError, OverflowError):
        return raw[:16]


def _recent_line(row: SourceItem, source: str) -> str:
    """Sender, subject, and date. The stored summary is never copied into the prompt."""
    when = _show_date(row.item_date)
    sender = (row.owner_id or "").strip()
    if not sender:
        people = (row.entities or {}).get("people") or []
        sender = str(people[0]).strip() if people else ""
    if source in MAIL_SOURCES:
        parts = [row.name or row.item_id]
        if sender:
            parts.append(sender)
        if when:
            parts.append(when)
        return "  • " + " — ".join(parts)
    if source in EVENT_SOURCES:
        parts = [part for part in (row.name or row.item_id, when) if part]
        return "  • " + " — ".join(parts)
    place = f" ({row.path})" if row.path else ""
    return f"  • {row.name or row.item_id}{place}" + (f" {when}" if when else "")


def _with_refresh_note(text: str, status: str) -> str:
    if status not in {"failed", "error"}:
        return text
    return text + "\n  The last refresh did not finish. Use this source's tools for a current list."


async def _visible_rows(session, agent: AgentConfig, customer_id: str, source: str, buyer: str) -> list[SourceItem]:
    result = await session.execute(
        select(SourceItem)
        .where(SourceItem.customer_id == customer_id, SourceItem.source == source)
        .order_by(SourceItem.name.asc())
    )
    rows = []
    allowed = set(agent.permissions.drive_folders)
    limited = source == "drive" and drive_folders_are_limited()
    for row in result.scalars().all():
        if source == "company_records" and agent.permissions.record_folders is not None:
            if row.path not in agent.permissions.record_folders:
                continue
        if limited:
            folder = (row.path or "").split("/")[0]
            if not allowed or folder not in allowed:
                continue
        if source == "uploads" and buyer and (row.owner_id or "") != buyer:
            continue
        rows.append(row)
    return rows


def _group(rows: list[SourceItem], descriptions: dict[str, str]) -> dict:
    grouped: dict[str, list[SourceItem]] = {}
    for row in rows:
        for key in _folder_keys(row.path):
            grouped.setdefault(key, []).append(row)
    folders = []
    for path in sorted(grouped, key=lambda value: (value.count("/"), value)):
        members = grouped[path]
        types = dict(Counter(row.doc_type or "unknown" for row in members))
        days = sorted(day for row in members for day in _days(row))
        folders.append(
            {
                "path": path,
                "depth": 2 if "/" in path else 1,
                "count": len(members),
                "doc_types": types,
                "date_from": days[0] if days else "",
                "date_to": days[-1] if days else "",
                "description": descriptions.get(path) or "",
            }
        )
    return {"folders": folders, "entities": _entities(rows), "recent": _recent(rows, 10)}


def _folder_text(folder: dict) -> str:
    kinds = folder.get("doc_types") or {}
    mostly = ""
    if kinds:
        top = max(kinds.items(), key=lambda item: item[1])[0]
        mostly = f", mostly {top}"
    span = ""
    if folder.get("date_from"):
        span = f", {folder['date_from']} to {folder.get('date_to') or folder['date_from']}"
    description = f". {folder['description']}" if folder.get("description") else ""
    indent = "    " if folder.get("depth", 1) > 1 else "  "
    return f"{indent}{folder['path']} — {folder['count']} files{mostly}{span}{description}"


def _fit(text: str, budget: int = CHAR_BUDGET) -> str:
    """Drop deeper folders, then older recent items, then extra file lines."""
    if len(text) <= budget:
        return text
    lines = text.split("\n")

    def drop(prefix: str) -> None:
        nonlocal lines
        indexes = [index for index, line in enumerate(lines) if line.startswith(prefix)]
        for index in reversed(indexes):
            if len("\n".join(line for line in lines if line is not None)) <= budget:
                break
            lines[index] = None
        lines = [line for line in lines if line is not None]

    drop("    ")
    drop("  • ")
    drop("  - ")
    fitted = "\n".join(lines)
    if len(fitted) > budget:
        fitted = fitted[:budget].rsplit("\n", 1)[0]
    return fitted


async def describe_view(
    session: AsyncSession,
    settings: Settings,
    *,
    customer_id: str,
    source: str,
    path: str | None,
    drive_folders: list[str] | None,
    buyer: str = "",
) -> dict:
    """Stored map, or a live folder-and-count listing when no map exists yet."""
    sync = await session.get(SourceSync, (customer_id, source))
    stored = await session.get(SourceMap, (customer_id, source))
    status = sync.status if sync else "idle"
    if stored is None or not isinstance(stored.body, dict):
        live = await live_overview(
            session,
            settings,
            customer_id=customer_id,
            source=source,
            path=path,
            drive_folders=drive_folders,
            buyer=buyer,
        )
        live["status"] = status
        coverage = await source_coverage(session, customer_id, source)
        live["catalog_items"] = coverage["catalog"]
        live["content_analyzed"] = coverage["analyzed"]
        live["embedded_items"] = coverage["embedded"]
        live["chunks"] = coverage["chunks"]
        return live
    body = {
        "source": source,
        "status": status,
        "updated_at": stored.updated_at.isoformat() if stored.updated_at else "",
        "folders": [_public_folder(folder) for folder in stored.body.get("folders") or []],
        "entities": list(stored.body.get("entities") or []),
        "recent": list(stored.body.get("recent") or []),
    }
    coverage = await source_coverage(session, customer_id, source)
    body["catalog_items"] = coverage["catalog"]
    body["content_analyzed"] = coverage["analyzed"]
    body["embedded_items"] = coverage["embedded"]
    body["chunks"] = coverage["chunks"]
    if source == "drive" and drive_folders is not None:
        allowed = set(drive_folders)
        body["folders"] = [folder for folder in body["folders"] if (folder.get("path") or "").split("/")[0] in allowed]
        body["recent"] = [item for item in body["recent"] if (item.get("path") or "").split("/")[0] in allowed]
    if buyer and source == "uploads":
        rows = await _visible_rows_buyer(session, customer_id, buyer)
        grouped = _group(rows, {})
        body["folders"] = grouped["folders"]
        body["entities"] = grouped["entities"]
        body["recent"] = grouped["recent"]
    if path:
        prefix = path.strip().strip("/")
        body["folders"] = [
            folder
            for folder in body["folders"]
            if folder.get("path") == prefix or str(folder.get("path") or "").startswith(prefix + "/")
        ]
        body["recent"] = [
            item for item in body["recent"] if str(item.get("path") or "") == prefix or str(item.get("path") or "").startswith(prefix + "/")
        ]
    return body


async def folders_view(session: AsyncSession, customer_id: str, source: str, folders: list[str], path: str | None) -> dict:
    """Built only from the items in these folders. The stored map covers every folder, so it is not used."""
    result = await session.execute(
        select(SourceItem).where(
            SourceItem.customer_id == customer_id, SourceItem.source == source, SourceItem.path.in_(folders)
        )
    )
    prefix = (path or "").strip().strip("/")
    rows = [row for row in result.scalars().all() if not prefix or row.path == prefix or row.path.startswith(prefix + "/")]
    return {"source": source, "catalog_items": len(rows), **_group(rows, {})}


def _public_folder(folder: dict) -> dict:
    return {key: value for key, value in folder.items() if key != "signature"}


async def _visible_rows_buyer(session, customer_id: str, buyer: str) -> list[SourceItem]:
    result = await session.execute(
        select(SourceItem).where(SourceItem.customer_id == customer_id, SourceItem.source == "uploads")
    )
    return [row for row in result.scalars().all() if (row.owner_id or "") == buyer]


async def live_overview(
    session: AsyncSession,
    settings: Settings,
    *,
    customer_id: str,
    source: str,
    path: str | None,
    drive_folders: list[str] | None,
    buyer: str = "",
) -> dict:
    note = "No catalog yet. Counts come from the current listing, without descriptions."
    try:
        if source == "drive":
            folders = await _live_drive(settings, drive_folders)
        elif source == "uploads":
            folders = await _live_uploads(session, customer_id, buyer)
        else:
            folders = await _live_other(settings, source)
    except Exception as exc:
        logger.warning("Live source listing failed for %s", source, exc_info=True)
        folders = []
        note = f"No catalog yet. {exc}"
    if path:
        prefix = path.strip().strip("/")
        folders = [folder for folder in folders if folder.get("path") == prefix or str(folder.get("path") or "").startswith(prefix + "/")]
    return {"source": source, "folders": folders, "entities": [], "recent": [], "note": note}


async def _live_drive(settings: Settings, drive_folders: list[str] | None) -> list[dict]:
    if drive_folders is not None and not drive_folders:
        return []
    allowed = set(drive_folders) if drive_folders is not None else None
    from app.connectors.google_drive import GoogleDriveClient

    client = GoogleDriveClient(settings)
    folders = []
    for key, folder_id in settings.drive_folders.items():
        if allowed is not None and key not in allowed:
            continue
        count = None
        if client.configured():
            try:
                files = await asyncio.to_thread(client.list_folder, folder_id, 100)
                count = len([item for item in files if item.get("mimeType") != "application/vnd.google-apps.folder"])
            except Exception:
                count = None
        folders.append({"path": key, "depth": 1, "count": count, "doc_types": {}, "description": ""})
    return folders


async def _live_uploads(session: AsyncSession, customer_id: str, buyer: str) -> list[dict]:
    result = await session.execute(select(UploadedItem).where(UploadedItem.customer_id == customer_id))
    counts: Counter[str] = Counter()
    for row in result.scalars().all():
        if buyer and (row.author or "") != buyer:
            continue
        counts[row.parent or "(root)"] += 1
    return [
        {"path": path, "depth": 1, "count": count, "doc_types": {}, "description": ""}
        for path, count in sorted(counts.items())
    ]


async def _live_other(settings: Settings, source: str) -> list[dict]:
    if source == "website":
        url = (settings.company_website_url or "").strip()
        return [{"path": url or "/", "depth": 1, "count": None, "doc_types": {}, "description": ""}]
    if source == "email":
        return await _live_count(settings, "INBOX", _email_count)
    if source == "gmail":
        return await _live_count(settings, "INBOX", _gmail_count)
    if source == "outlook_mail":
        return await _live_count(settings, "Inbox", _outlook_mail_count)
    if source == "google_calendar":
        return await _live_count(settings, "primary", _google_calendar_count)
    if source == "outlook_calendar":
        return await _live_count(settings, "calendar", _outlook_calendar_count)
    if source == "onedrive":
        return await _live_count(settings, "OneDrive", _onedrive_count)
    return []


async def _live_count(settings: Settings, path: str, counter) -> list[dict]:
    try:
        count = await asyncio.to_thread(counter, settings)
    except Exception:
        count = None
    return [{"path": path, "depth": 1, "count": count, "doc_types": {}, "description": ""}]


def _email_count(settings: Settings) -> int | None:
    if not settings.imap_configured:
        return None
    from app.connectors.imap_smtp import MailClient

    return len(MailClient(settings).list_messages("INBOX", False, 50))


def _gmail_count(settings: Settings) -> int | None:
    from app.connectors.gmail import GmailClient

    client = GmailClient(settings)
    if not client.configured():
        return None
    rows, _token = client.search("", None, None, None, None, 50, None)
    return len(rows)


def _outlook_mail_count(settings: Settings) -> int | None:
    from app.connectors.microsoft_graph import GraphClient

    client = GraphClient(settings)
    if not client.configured():
        return None
    rows, _next = client.messages("", None, None, None, 50)
    return len(rows)


def _onedrive_count(settings: Settings) -> int | None:
    from app.connectors.microsoft_drive import MicrosoftDriveClient

    client = MicrosoftDriveClient(settings)
    if not client.configured():
        return None
    drive = client.my_drive()
    files, _more = client.newest_children(drive["id"], "root", 100)
    return len(files)


def _google_calendar_count(settings: Settings) -> int | None:
    from app.connectors.google_calendar import CalendarClient

    client = CalendarClient(settings)
    if not client.configured():
        return None
    rows, _token = client.search("", None, None, "primary", 50, None)
    return len(rows)


def _outlook_calendar_count(settings: Settings) -> int | None:
    from app.connectors.microsoft_graph import GraphClient

    client = GraphClient(settings)
    if not client.configured():
        return None
    rows, _next = client.events("", None, None, 50)
    return len(rows)
