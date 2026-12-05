"""Shared limits and the meaning-search used by every source."""

from __future__ import annotations

import json
import logging
import re
import time

from sqlalchemy import select

from app.core.permissions import scoped_customer_id
from app.core.types import ToolContext
from app.db.models import Message, SourceItem, utcnow
from app.knowledge.index import QUERY_TASK, search_chunks
from app.llm.gemini_client import GeminiNotConfigured

logger = logging.getLogger(__name__)

NOT_BUILT = "No embeddings for this source; use search_items, which searches names and summaries."


EXCERPT_CHARS = 800
FIND_RESULT_CHARS = 4000


def clamp(value: int | None, default: int, upper: int) -> int:
    if value is None:
        return default
    return max(1, min(int(value), upper))


def page_offset(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        return max(0, int(cursor))
    except ValueError:
        return 0


def date_ok(stamp: str | None, date_from: str | None, date_to: str | None) -> bool:
    if not date_from and not date_to:
        return True
    day = (stamp or "")[:10]
    if not day:
        return False
    if date_from and day < date_from:
        return False
    if date_to and day > date_to:
        return False
    return True


def matches_text(row: dict, words: str) -> bool:
    if not words:
        return True
    haystack = " ".join(str(row.get(key) or "") for key in ("name", "text", "author", "item_id")).lower()
    return words.lower() in haystack


def public_item(row: dict) -> dict:
    item = {
        "item_id": row.get("item_id"),
        "name": row.get("name"),
        "date": row.get("date"),
        "item_type": row.get("item_type"),
        "author": row.get("author"),
        "parent": row.get("parent"),
    }
    snippet = " ".join(str(row.get("snippet") or "").split())
    if snippet:
        item["snippet"] = snippet[:300]
    return item


def find_in_text(
    text: str,
    query: str,
    context_lines: int = 10,
    limit: int | None = None,
    regex: bool = False,
    notebook: bool = False,
) -> list[dict]:
    """Matching lines, best matches first. Line numbers start at 1.

    A notebook returns the whole cell. Other text returns the surrounding lines, up to ten on each side.
    Terms are whole words, case-insensitive. A regular expression matches the line as written.
    """
    lines = (text or "").splitlines()
    window = max(0, min(int(context_lines), 10))
    cells = _notebook_cells(lines) if notebook else []
    scored: list[tuple[int, int]] = []
    if regex:
        try:
            pattern = re.compile(str(query or ""), re.IGNORECASE)
        except re.error:
            return []
        for index, line in enumerate(lines):
            if pattern.search(line):
                scored.append((1, index))
    else:
        terms: list[str] = []
        for word in re.findall(r"\w+", str(query or ""), flags=re.UNICODE):
            term = word.lower()
            if term not in terms:
                terms.append(term)
        if not terms:
            return []
        for index, line in enumerate(lines):
            words = {word.lower() for word in re.findall(r"\w+", line, flags=re.UNICODE)}
            hits = sum(1 for term in terms if term in words)
            if hits:
                scored.append((hits, index))
    scored.sort(key=lambda item: (-item[0], item[1]))
    if cells:
        best: dict[tuple[int, int], tuple[int, int]] = {}
        for hits, index in scored:
            span = next((item for item in cells if item[0] <= index < item[1]), (index, index + 1))
            current = best.get(span)
            if current is None or hits > current[0] or (hits == current[0] and index < current[1]):
                best[span] = (hits, index)
        scored = sorted(best.values(), key=lambda item: (-item[0], item[1]))
    chosen = scored if limit is None else scored[: max(0, int(limit))]
    matches = []
    for hits, index in chosen:
        start, end = _excerpt_span(lines, index, window, cells)
        if not cells:
            start, end = _within_chars(lines, index, start, end)
        excerpt = "\n".join(lines[start:end])
        if not cells and len(excerpt) > EXCERPT_CHARS:
            excerpt = _around_match(excerpt, query, regex)
        matches.append({"line": index + 1, "terms": hits, "excerpt": excerpt})
    return matches


def fit_find_result(result: dict, max_chars: int = FIND_RESULT_CHARS) -> dict:
    """Keep the find result valid JSON at or under max_chars, and count what was left out."""
    matches = [dict(item) for item in result.get("matches") or [] if isinstance(item, dict)]
    omitted = 0

    def packed(rows: list[dict], count: int) -> dict:
        body = dict(result)
        body["matches"] = rows
        if count:
            body["omitted"] = count
            note = str(body.get("note") or "").strip()
            extra = f"{count} matches omitted."
            body["note"] = f"{note} {extra}".strip() if note else extra
        return body

    while matches and len(json.dumps(packed(matches, omitted), ensure_ascii=False)) > max_chars:
        excerpt = str(matches[-1].get("excerpt") or "")
        if len(excerpt) > 80:
            matches[-1]["excerpt"] = excerpt[: max(40, len(excerpt) // 2)]
            continue
        matches.pop()
        omitted += 1
    return packed(matches, omitted)


_ITEM_NOTE = re.compile(
    r"(?P<name>[^|\n]+?) \| (?P<source>[^|\n]*?) \| (?P<folder>[^|\n]*?) \| "
    r"(?P<date>[^|\n]*?) \| (?P<item_id>[^|\n\]]+)"
)


def collect_known_items(messages: list) -> list[dict]:
    """Items a conversation has already returned, newest identity kept once."""
    found: list[dict] = []
    seen: set[str] = set()

    def add(name: str, item_id: str, source: str = "", folder: str = "", date: str = "") -> None:
        item_id = item_id.strip().rstrip("]")
        name = name.strip()
        if not item_id and not name:
            return
        key = item_id or name.lower()
        if key in seen:
            return
        seen.add(key)
        found.append({
            "name": name,
            "item_id": item_id,
            "source": source.strip(),
            "folder": folder.strip(),
            "date": date.strip()[:10],
        })

    def take(item: dict) -> None:
        if not isinstance(item, dict):
            return
        add(
            str(item.get("name") or ""),
            str(item.get("item_id") or ""),
            str(item.get("source") or ""),
            str(item.get("parent") or item.get("folder") or ""),
            str(item.get("date") or ""),
        )
        children = item.get("items")
        if isinstance(children, list):
            for child in children:
                take(child)
        groups = item.get("searches")
        if isinstance(groups, list):
            for group in groups:
                if isinstance(group, dict):
                    take(group)
        note = item.get("note")
        if isinstance(note, str):
            for match in _ITEM_NOTE.finditer(note):
                add(match.group("name"), match.group("item_id"), match.group("source"), match.group("folder"), match.group("date"))

    for message in messages:
        content = getattr(message, "content", None) or {}
        if getattr(message, "type", None) != "function_response":
            continue
        result = content.get("result")
        if isinstance(result, dict):
            take(result)
    return found


def unknown_item_message(known: list[dict]) -> str:
    shown = [f"{item['name']} ({item['item_id']})" for item in known if item.get("item_id")]
    return "Unknown item_id. Known items in this conversation: " + ", ".join(shown)


def resolve_against(value: str, known: list[dict]) -> tuple[str, dict | None]:
    """Use a known id as-is, or a unique item name. An unknown id lists the known items."""
    text = str(value or "").strip()
    identified = [item for item in known if item.get("item_id")]
    if not identified:
        return text, None
    if any(item["item_id"] == text for item in identified):
        return text, None
    named = [item for item in identified if item.get("name") and item["name"].lower() == text.lower()]
    if len(named) == 1:
        return named[0]["item_id"], None
    return "", {"error": unknown_item_message(identified)}


async def resolve_item_reference(ctx: ToolContext, value: str) -> tuple[str, dict | None]:
    if not ctx.conversation_id:
        return str(value or ""), None
    rows = list(
        (
            await ctx.session.execute(
                select(Message).where(Message.conversation_id == ctx.conversation_id).order_by(Message.seq)
            )
        ).scalars().all()
    )
    return resolve_against(str(value or ""), collect_known_items(rows))


def _notebook_cells(lines: list[str]) -> list[tuple[int, int]]:
    """Spans of cells written as 'Code:' or 'Note:' blocks."""
    starts = [
        index
        for index, line in enumerate(lines)
        if line in {"Code:", "Note:"} and (index == 0 or lines[index - 1] == "")
    ]
    spans = []
    for number, start in enumerate(starts):
        end = starts[number + 1] if number + 1 < len(starts) else len(lines)
        while end > start and lines[end - 1] == "":
            end -= 1
        spans.append((start, end))
    return spans


def _excerpt_span(
    lines: list[str],
    index: int,
    window: int,
    cells: list[tuple[int, int]],
) -> tuple[int, int]:
    for start, end in cells:
        if start <= index < end:
            return start, end
    return max(0, index - window), min(len(lines), index + window + 1)


def _within_chars(lines: list[str], index: int, start: int, end: int) -> tuple[int, int]:
    """Grow outward from the matching line while the excerpt stays short. Document lines can be whole paragraphs."""
    low, high = index, index + 1
    size = len(lines[index])
    grew = True
    while grew:
        grew = False
        if low > start and size + len(lines[low - 1]) + 1 <= EXCERPT_CHARS:
            low -= 1
            size += len(lines[low]) + 1
            grew = True
        if high < end and size + len(lines[high]) + 1 <= EXCERPT_CHARS:
            size += len(lines[high]) + 1
            high += 1
            grew = True
    return low, high


def _around_match(line: str, query: str, regex: bool) -> str:
    """The part of one very long line that surrounds the first match."""
    words = [str(query or "")] if regex else [rf"\b{re.escape(word)}\b" for word in re.findall(r"\w+", str(query or ""))]
    found = [match.start() for word in words if (match := re.search(word, line, re.IGNORECASE))]
    start = max(0, min(found, default=0) - EXCERPT_CHARS // 2)
    return line[start : start + EXCERPT_CHARS]


def finish_text(text: str, offset: int | None, limit: int, note: str = "", reserve: int = 800) -> dict:
    """Return one window of a long text and where the next window starts."""
    start = max(0, int(offset or 0))
    body = text or ""
    window = max(500, int(limit) - max(0, int(reserve)))
    chunk = body[start : start + window]
    fields: dict = {"text": chunk}
    notes = [note.strip()] if note and note.strip() else []
    end = start + len(chunk)
    if end < len(body):
        fields["truncated"] = True
        fields["continue_from"] = end
        fields["total_characters"] = len(body)
        notes.append(f"PARTIAL: read characters {start}–{end} of at least {len(body)}; say so or continue")
    if notes:
        fields["note"] = " ".join(notes)
    return fields


def page(rows: list[dict], offset: int, limit: int) -> dict:
    window = rows[offset : offset + limit]
    result: dict = {"items": [public_item(row) for row in window]}
    if offset + limit < len(rows):
        result["next_cursor"] = str(offset + limit)
    return result


async def search_knowledge(
    ctx: ToolContext,
    source: str,
    query: str,
    sources: list[str] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    item_type: str | None = None,
    top_k: int | None = None,
) -> dict:
    if source not in ctx.data_sources:
        return {"error": "This agent cannot search that source.", "allowed_sources": list(ctx.data_sources)}
    if sources and source not in sources:
        return {"error": f"This tool searches {source}."}
    try:
        vector = await ctx.gemini.embed(query, task_type=QUERY_TASK)
    except GeminiNotConfigured:
        return {"error": "Embeddings are not configured. Set GEMINI_API_KEY."}
    except Exception as exc:
        return {"error": f"Could not embed the question: {exc}"}
    limit = clamp(top_k, 5, 15)
    found = await search_chunks(
        ctx.session,
        customer_id=ctx.customer_id,
        sources=[source],
        query_embedding=vector,
        limit=limit * 4,
        folders=ctx.permissions.record_folders if source == "company_records" else None,
    )
    passages = []
    for row in found:
        if not _passage_allowed(ctx, row):
            continue
        if item_type and (row.get("item_type") or "") != item_type:
            continue
        if not date_ok(row.get("item_date"), date_from, date_to):
            continue
        passages.append(
            {
                "source": row["source"],
                "item_id": row["item_id"],
                "name": row["name"],
                "passage": row["passage"],
                "score": row["score"],
            }
        )
        if len(passages) >= limit:
            break
    summaries = await _summaries(ctx.session, ctx.customer_id, source, [item["item_id"] for item in passages])
    for passage in passages:
        passage["summary"] = summaries.get(str(passage["item_id"]), "")
    result: dict = {"passages": passages}
    if not passages:
        result["note"] = NOT_BUILT
    return result


async def attach_catalog(ctx: ToolContext, source: str, result: dict) -> dict:
    """Add the catalog summary, doc type, and dates onto listed items."""
    if not isinstance(result, dict):
        return result
    items = result.get("items")
    if not isinstance(items, list) or not items:
        return result
    rows = await _rows_by_id(ctx.session, ctx.customer_id, source, [item.get("item_id") for item in items])
    for item in items:
        _paint(item, rows.get(str(item.get("item_id") or "")))
    return result


async def merge_catalog_search(
    ctx: ToolContext,
    source: str,
    query: str,
    result: dict,
    parent: str | None = None,
) -> dict:
    """Keep the source's own hits, and add catalog hits on name, path, summary, and entities."""
    result = await attach_catalog(ctx, source, result)
    if not isinstance(result, dict) or result.get("error") or not (query or "").strip():
        if isinstance(result, dict) and parent:
            result["items"] = [
                item
                for item in list(result.get("items") or [])
                if _folder_matches(str(item.get("parent") or ""), parent, missing_ok=True)
            ]
        return result
    items = [
        item
        for item in list(result.get("items") or [])
        if _folder_matches(str(item.get("parent") or ""), parent, missing_ok=True)
    ]
    seen = {str(item.get("item_id") or "") for item in items}
    needle = query.strip().lower()
    for row in await _catalog_rows(ctx.session, ctx.customer_id, source):
        if row.item_id in seen or not _catalog_visible(ctx, source, row):
            continue
        if not _folder_matches(row.path or "", parent, missing_ok=False):
            continue
        blob = " ".join(
            [
                row.name or "",
                row.path or "",
                row.summary or "",
                " ".join(str(value) for values in (row.entities or {}).values() if isinstance(values, list) for value in values),
            ]
        ).lower()
        if needle not in blob:
            continue
        painted = _paint({}, row)
        painted["_from_catalog"] = True
        items.append(painted)
        seen.add(row.item_id)
        if len(items) >= 50:
            break
    result["items"] = _rank_matches(query, items)
    return result


def _rank_matches(query: str, items: list[dict]) -> list[dict]:
    """Name and summary matches come before matches that exist only in the full text."""
    needle = " ".join(str(query or "").lower().split())
    words = [word for word in needle.split() if len(word) >= 3]

    def hits(blob: str) -> bool:
        if needle and needle in blob:
            return True
        return bool(words) and all(word in blob for word in words)

    ranked = []
    for item in items:
        name = f"{item.get('name') or ''} {item.get('parent') or ''}".lower()
        summary = str(item.get("summary") or "").lower()
        from_catalog = bool(item.pop("_from_catalog", False))
        if hits(name):
            reason = "name"
        elif hits(summary):
            reason = "summary"
        elif from_catalog:
            reason = "catalog"
        else:
            reason = "full text"
        item["matched_because"] = {
            "name": "Matched in the name.",
            "summary": "Matched in the summary.",
            "catalog": "Matched in the catalog.",
            "full text": "Matched only in the full text.",
        }[reason]
        ranked.append(({"name": 0, "summary": 1, "catalog": 2, "full text": 3}[reason], item))
    ranked.sort(key=lambda pair: pair[0])
    return [item for _rank, item in ranked]


WEAK_MATCHES = "Weak matches only. Retry with synonyms and Hebrew terms before concluding."
FOLDER_ONLY = "This covers one folder; use search_items to search all of the source."
SHORT_FILE = "No matches. The file is short; read it to confirm."
NO_MATCHES = "0 matches for these terms; try other terms or read the file,"


def append_note(result: dict, sentence: str) -> None:
    note = str(result.get("note") or "").strip()
    if sentence in note:
        return
    result["note"] = f"{note} {sentence}".strip() if note else sentence


def _has_hebrew(text: str) -> bool:
    return any("\u0590" <= char <= "\u05FF" for char in text or "")


def search_is_weak(result: dict) -> bool:
    """Empty, or every hit is only in the full text. An error is not a weak search."""
    if not isinstance(result, dict) or result.get("error"):
        return False
    items = result.get("items")
    if not isinstance(items, list):
        return False
    return not items or all(
        isinstance(item, dict) and item.get("matched_because") == "Matched only in the full text."
        for item in items
    )


def terms_from_text(text: str) -> list[str]:
    """The JSON array of terms from a Flash-Lite expansion, capped and de-duplicated."""
    match = re.search(r"\[[\s\S]*?\]", text or "")
    if not match:
        return []
    try:
        loaded = json.loads(match.group(0))
    except json.JSONDecodeError:
        return []
    if not isinstance(loaded, list):
        return []
    terms: list[str] = []
    seen: set[str] = set()
    for item in loaded:
        term = str(item).replace("'", "").strip()
        key = term.casefold()
        if not term or key in seen:
            continue
        seen.add(key)
        terms.append(term)
        if len(terms) >= 8:
            break
    return terms


def _labeled(terms: str, result: dict) -> dict:
    items = result.get("items") if isinstance(result, dict) and isinstance(result.get("items"), list) else []
    labeled: dict = {"terms": terms, "items": list(items)}
    if isinstance(result, dict) and result.get("note"):
        labeled["note"] = result["note"]
    if isinstance(result, dict) and result.get("error"):
        labeled["error"] = str(result["error"])
    return labeled


async def expand_weak_search(ctx: ToolContext, query: str, first: dict, search_again) -> dict:
    """One Flash-Lite call, then a second search, when the English result is weak.

    Both sets are returned, each labeled with the terms that produced it.
    A query that already contains Hebrew, a strong result, or a client with no
    expansion method is returned as the first search.
    """
    if not search_is_weak(first) or _has_hebrew(query) or not str(query or "").strip():
        return first
    expand = getattr(getattr(ctx, "gemini", None), "expand_terms", None)
    if expand is None:
        return first
    started = time.perf_counter()
    started_at = utcnow()
    try:
        response = await expand(query)
    except GeminiNotConfigured:
        return first
    except Exception as exc:
        await _record_expansion(ctx, query, None, str(exc), started_at, int((time.perf_counter() - started) * 1000))
        return first
    duration_ms = int((time.perf_counter() - started) * 1000)
    await _record_expansion(ctx, query, response, "", started_at, duration_ms)
    terms = [
        term
        for term in terms_from_text(getattr(response, "text", None) or "")
        if term.casefold() != query.strip().casefold()
    ]
    if not terms:
        return first
    second_query = " OR ".join(terms)
    second = await search_again(second_query)
    if not isinstance(second, dict):
        second = {}
    return {
        "searches": [_labeled(query, first), _labeled(second_query, second)],
        "expanded_terms": terms,
    }


async def _record_expansion(ctx: ToolContext, query: str, response, error: str, started_at, duration_ms: int) -> None:
    if ctx.session is None or not ctx.run_id or not ctx.conversation_id:
        return
    try:
        from app.core.run_log import record_expansion_call

        await record_expansion_call(
            ctx.session,
            run_id=ctx.run_id,
            conversation_id=ctx.conversation_id,
            model=ctx.settings.gemini_expansion_model,
            query=query,
            response=response,
            error=error,
            started_at=started_at,
            duration_ms=duration_ms,
        )
    except Exception:
        logger.exception("Could not record the query expansion call")


def annotate_search(result: dict) -> dict:
    """An empty search, or one whose hits are only in the full text, asks for another try."""
    if not isinstance(result, dict) or result.get("error"):
        return result
    items = result.get("items")
    if not isinstance(items, list):
        return result
    only_full_text = all(
        isinstance(item, dict) and item.get("matched_because") == "Matched only in the full text."
        for item in items
    )
    if not items or only_full_text:
        append_note(result, WEAK_MATCHES)
    return result


def _paint(item: dict, row: SourceItem | None) -> dict:
    item["summary"] = row.summary if row else ""
    item["doc_type"] = row.doc_type if row else ""
    item["key_dates"] = row.key_dates or {} if row else {}
    if row and (row.path or ""):
        item["parent"] = row.path
    if row and not item.get("item_id"):
        item["item_id"] = row.item_id
        item["name"] = row.name
        item["date"] = row.item_date
    return item


def _folder_matches(path: str, parent: str | None, *, missing_ok: bool) -> bool:
    folder = (parent or "").strip().strip("/")
    if not folder:
        return True
    stored = (path or "").strip()
    if not stored:
        return missing_ok
    lowered = stored.lower()
    wanted = folder.lower()
    return lowered == wanted or lowered.startswith(wanted + "/")


def _catalog_visible(ctx: ToolContext, source: str, row: SourceItem) -> bool:
    if source == "company_records" and ctx.permissions.record_folders is not None:
        return row.path in ctx.permissions.record_folders
    if source == "drive" and ctx.settings.drive_folders:
        folder = (row.path or "").split("/")[0]
        return bool(folder) and folder in set(ctx.permissions.drive_folders)
    if source == "uploads" and ctx.permissions.enforce_customer_scope:
        buyer, error = scoped_customer_id(ctx, None)
        if error or not buyer:
            return False
        return (row.owner_id or "") == buyer
    return True


async def _catalog_rows(session, customer_id: str, source: str) -> list[SourceItem]:
    result = await session.execute(
        select(SourceItem).where(SourceItem.customer_id == customer_id, SourceItem.source == source)
    )
    return list(result.scalars().all())


async def _rows_by_id(session, customer_id: str, source: str, item_ids: list) -> dict[str, SourceItem]:
    ids = [str(item_id) for item_id in item_ids if item_id]
    if not ids:
        return {}
    result = await session.execute(
        select(SourceItem).where(
            SourceItem.customer_id == customer_id,
            SourceItem.source == source,
            SourceItem.item_id.in_(ids),
        )
    )
    return {row.item_id: row for row in result.scalars().all()}


async def _summaries(session, customer_id: str, source: str, item_ids: list) -> dict[str, str]:
    rows = await _rows_by_id(session, customer_id, source, item_ids)
    return {item_id: row.summary or "" for item_id, row in rows.items()}


def _passage_allowed(ctx: ToolContext, row: dict) -> bool:
    if row["source"] == "drive" and ctx.settings.drive_folders:
        folders = ctx.permissions.drive_folders
        return bool(folders) and row.get("folder") in folders
    if row["source"] == "uploads" and ctx.permissions.enforce_customer_scope:
        buyer, error = scoped_customer_id(ctx, None)
        if error or not buyer:
            return False
        return row.get("owner_id") == buyer
    return True


async def read_items(ctx: ToolContext, source: str, item_ids: list[str], read_one) -> dict:
    """Read up to five items. Each item is truncated on its own and keeps a valid result."""
    if not isinstance(item_ids, list) or not item_ids:
        return {"error": "item_ids is required."}
    if len(item_ids) > 5:
        return {"error": "At most 5 items can be read at once."}
    limit = ctx.settings.tool_result_max_chars
    items = []
    for item_id in item_ids:
        loaded = await read_one(ctx, item_id=str(item_id), max_chars=limit)
        if not isinstance(loaded, dict):
            loaded = {"item_id": str(item_id), "error": "Could not read that item."}
        items.append(loaded)
    return {"items": items}
