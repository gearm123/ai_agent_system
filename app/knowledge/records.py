"""Company API catalogs: allowed GET list endpoints synced into the knowledge base, one item per record."""

from __future__ import annotations

import hashlib
import json
import re
from types import SimpleNamespace
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.connectors import get_company_api
from app.connectors.api_connections import connection_settings, load_connections
from app.core.permissions import path_allowed
from app.db.models import CompanyRecord, CustomerConfig, CustomerSource, KnowledgeChunk, SourceItem, SourceMap, SourceSync, utcnow

SOURCE = "company_records"
MAX_RECORDS = 5000
PAGE_SIZE = 100
_PATH = re.compile(r"/[A-Za-z0-9_\-./]{0,150}")
_PARAM = r"^[A-Za-z0-9_\-.\[\]]{0,50}$"
_SECRET_WORDS = ("password", "secret", "token", "api_key", "apikey", "authorization")
_NAME_FIELDS = ("name", "title", "address", "subject", "label", "number")
_OFFSET_PARAMS = {"offset", "skip", "start"}


class Catalog(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    id_field: str = Field(default="", max_length=50)
    page_param: str = Field(default="", pattern=_PARAM)
    limit_param: str = Field(default="", pattern=_PARAM)
    max_records: int = Field(default=1000, ge=1, le=MAX_RECORDS)
    visitor_visible: bool = False

    @field_validator("path")
    @classmethod
    def plain_path(cls, value: str) -> str:
        path = "/" + value.strip().strip("/")
        if len(path) < 2 or ".." in path or not _PATH.fullmatch(path):
            raise ValueError("A catalog path is a plain list endpoint such as /listings.")
        return path


def allowed(path: str, allowed_paths: list[str]) -> bool:
    scope = SimpleNamespace(
        permissions=SimpleNamespace(company_api_paths=[]), settings=SimpleNamespace(company_api_paths=allowed_paths)
    )
    return path_allowed(scope, path)


def folder_of(path: str) -> str:
    """The folder a catalog's records are stored under."""
    return path.strip().strip("/")[:100]


def visitor_folders(catalogs: list[dict]) -> list[str]:
    """Folders of the catalogs marked visible to website visitors. A folder also listed as hidden stays hidden."""
    shown = {folder_of(str(raw.get("path") or "")) for raw in catalogs if raw.get("visitor_visible") is True}
    hidden = {folder_of(str(raw.get("path") or "")) for raw in catalogs if raw.get("visitor_visible") is not True}
    return sorted(shown - hidden - {""})


def _rows(payload: Any, path: str) -> list:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        if "error" in payload:
            raise RuntimeError(f"{path}: {str(payload['error'])[:200]}")
        last = path.rsplit("/", 1)[-1]
        for key in (last, last.replace("-", "_"), "data", "items", "results", "records"):
            if isinstance(payload.get(key), list):
                return payload[key]
        lists = [value for value in payload.values() if isinstance(value, list)]
        if len(lists) == 1:
            return lists[0]
    raise RuntimeError(f"{path} did not return a list of records.")


def _lines(value: Any, label: str = "") -> list[str]:
    """One 'field: value' line per value. Secret-looking fields are left out."""
    if isinstance(value, dict):
        found: list[str] = []
        for key, item in value.items():
            if not any(word in str(key).lower() for word in _SECRET_WORDS):
                found.extend(_lines(item, f"{label}.{key}" if label else str(key)))
        return found
    if isinstance(value, list):
        if all(not isinstance(item, (dict, list)) for item in value):
            return [f"{label}: {', '.join(str(item) for item in value)}"] if value else []
        return [line for number, item in enumerate(value, 1) for line in _lines(item, f"{label}.{number}")]
    return [] if value in (None, "") else [f"{label}: {' '.join(str(value).split())}"]


def _prefix(slug: str) -> str:
    """Folders of an additional connection. A catalog path cannot hold "@", so they never meet the first one's."""
    return f"@{slug}/"


def company_catalogs(company: Any) -> list[dict]:
    """The catalogs of every connection, each additional one's path under its folder prefix."""
    if company is None:
        return []
    found = list(company.company_api_catalogs)
    for item in company.company_api_connections:
        found += [{**raw, "path": _prefix(item.slug) + folder_of(str(raw.get("path") or ""))} for raw in item.catalogs]
    return found


async def collect_company(settings: Settings, company: Any) -> list[dict]:
    """Every record of every connection's catalogs. Any failure fails the whole listing."""
    if not company_catalogs(company):
        raise RuntimeError("No API catalog is configured.")
    items = await collect(settings, company.company_api_catalogs) if company.company_api_catalogs else []
    for connection in company.company_api_connections:
        if connection.catalogs:
            bound = connection_settings(settings, connection)
            items += await collect(bound, connection.catalogs, prefix=_prefix(connection.slug))
    return items


def record_item(catalog: Catalog, record: dict, prefix: str = "") -> dict:
    key = record.get(catalog.id_field) if catalog.id_field else None
    if key in (None, ""):
        key = record.get("id")
    if key in (None, ""):
        key = hashlib.sha256(json.dumps(record, sort_keys=True, default=str).encode()).hexdigest()[:16]
    folder = prefix + catalog.path.strip("/")
    item_id = f"{folder}/{key}"
    if len(item_id) > 200:
        item_id = f"{folder[:100]}/{hashlib.sha256(item_id.encode()).hexdigest()}"
    title = next((str(record[name]) for name in _NAME_FIELDS if record.get(name) not in (None, "")), "")
    name = f"{title} ({folder} {key})" if title else f"{folder} {key}"
    return {
        "item_id": item_id,
        "name": name[:500],
        "text": "\n".join([f"Record from {catalog.path}", *_lines(record)]),
        "path": folder[:100],
        "folder": folder[:100],
        "item_type": "other",
        "skip_describe": True,  # no model call per record
    }


async def collect(settings: Settings, catalogs: list[dict], prefix: str = "") -> list[dict]:
    """Every record of every catalog, up to each one's limit. A failed request fails the whole listing,
    so records are never dropped because a page could not be read."""
    if not catalogs:
        raise RuntimeError("No API catalog is configured.")
    api = get_company_api(settings)
    items: dict[str, dict] = {}
    for raw in catalogs:
        catalog = Catalog.model_validate(raw)
        if not allowed(catalog.path, settings.company_api_paths):
            raise RuntimeError(f"{catalog.path} is not under an allowed API path.")
        found: dict[str, dict] = {}
        offset, number = 0, 1
        while len(found) < catalog.max_records:
            params: dict[str, Any] = {}
            if catalog.limit_param:
                params[catalog.limit_param] = PAGE_SIZE
            if catalog.page_param:
                params[catalog.page_param] = offset if catalog.page_param.lower() in _OFFSET_PARAMS else number
            rows = _rows(await api.request("GET", catalog.path, params=params or None), catalog.path)
            before = len(found)
            for record in rows:
                if isinstance(record, dict) and len(found) < catalog.max_records:
                    item = record_item(catalog, record, prefix)
                    found[item["item_id"]] = item
            offset, number = offset + len(rows), number + 1
            if not catalog.page_param or len(found) == before:  # an empty or repeated page is the end
                break
        items.update(found)
    return list(items.values())


async def store_record(session: AsyncSession, customer_id: str, item: dict) -> None:
    """The record's readable text, which search and read use with or without embeddings."""
    row = await session.get(CompanyRecord, (customer_id, item["item_id"]))
    if row is None:
        row = CompanyRecord(customer_id=customer_id, item_id=item["item_id"])
        session.add(row)
    if (row.name, row.path, row.text) != (item["name"], item["path"], item["text"]):
        row.name, row.path, row.text, row.updated_at = item["name"], item["path"], item["text"], utcnow()


async def apply_company_catalogs(session: AsyncSession, customer_id: str) -> None:
    """apply_catalogs for everything the company's connections now list."""
    config = await session.get(CustomerConfig, customer_id)
    catalogs = list((config.company_api_catalogs if config else None) or [])
    for connection in await load_connections(session, None, customer_id):
        catalogs += connection.catalogs
    await apply_catalogs(session, customer_id, catalogs)


async def apply_catalogs(session: AsyncSession, customer_id: str, catalogs: list[dict]) -> None:
    """Switch the source on and queue a sync, or with no catalogs left remove it and everything synced."""
    from app.knowledge.trigger import request_sync

    if catalogs:
        if await session.get(CustomerSource, (customer_id, SOURCE)) is None:
            session.add(CustomerSource(customer_id=customer_id, source=SOURCE))
        await request_sync(session, customer_id, [SOURCE])
        return
    await session.execute(delete(CompanyRecord).where(CompanyRecord.customer_id == customer_id))
    for model in (CustomerSource, SourceItem, KnowledgeChunk, SourceSync, SourceMap):
        await session.execute(delete(model).where(model.customer_id == customer_id, model.source == SOURCE))
    await session.commit()
