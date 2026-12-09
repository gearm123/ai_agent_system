"""Which company API writes can be undone: the configured mapping from a write path to its read or delete path."""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.connectors.api_connections import API_TOOL, find_connection, is_api_tool

_SLOT = re.compile(r"\{(\w+)\}")


class ReadField(BaseModel):
    """Where the read response holds a written field. With a scale, read value = written value * scale."""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1)
    scale: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def _name_only(cls, value: Any) -> Any:
        return {"field": value} if isinstance(value, str) else value


class WritePath(BaseModel):
    """PATCH /leads/{id} with read /leads/{id}, or POST /leads with delete /leads/{id}."""

    model_config = ConfigDict(extra="forbid")

    method: str
    path: str = Field(pattern=r"^/")
    read: str | None = Field(default=None, pattern=r"^/")
    delete: str | None = Field(default=None, pattern=r"^/")
    read_root: str | None = Field(default=None, min_length=1)  # the key that wraps the record in a response
    static_body: dict[str, Any] | None = None  # sent with every write and revert; never counted as a change
    field_map: dict[str, ReadField] | None = None  # written field -> read field
    body_root: str | None = Field(default=None, min_length=1)  # the key that wraps the fields in writes and reads
    read_only: bool | None = None  # a POST that only reads, such as a search: not a write

    @model_validator(mode="after")
    def _check(self) -> "WritePath":
        self.method = self.method.strip().upper()
        if self.method not in {"POST", "PUT", "PATCH"}:
            raise ValueError("method must be POST, PUT or PATCH")
        if self.read_only:
            if self.method != "POST" or self.read or self.delete:
                raise ValueError("read_only is only for a POST, without read or delete")
            return self
        if bool(self.read) == bool(self.delete):
            raise ValueError("give either read or delete")
        if self.delete and self.method != "POST":
            raise ValueError("delete is only for a POST that creates a record")
        if self.read and not set(_SLOT.findall(self.read)) <= {*_SLOT.findall(self.path), "fields"}:
            raise ValueError("read uses a name that path does not have")
        return self


@dataclass
class PathMatch:
    rule: WritePath
    values: dict[str, str]


# Workbook writes: revertible, so they run without waiting unless the company's rules say otherwise.
EXCEL_WRITE_TOOLS = ("excel_update_range", "excel_update_table_row", "excel_add_table_row")
# Task pane writes that run unless a rule says otherwise: Excel keeps the old cells, Word shows tracked changes.
PANE_AUTO_TOOLS = ("excel_write", "word_insert", "word_replace", "word_comment")
# Word writes: a whole-file change, so they wait for approval unless a rule says otherwise.
WORD_WRITE_TOOLS = ("word_create_document", "word_fill_placeholders", "word_replace_text", "word_append_paragraph")
# Outlook mail and calendar writes: they cannot be undone, so they wait for approval unless a rule names them.
GOOGLE_WRITE_TOOLS = (
    "gmail_reply_email",
    "gmail_create_draft",
    "google_calendar_create_event",
    "google_calendar_update_event",
    "google_calendar_cancel_event",
)

OUTLOOK_WRITE_TOOLS = (
    "outlook_send_email",
    "outlook_reply_email",
    "outlook_create_draft",
    "outlook_create_event",
    "outlook_update_event",
    "outlook_cancel_event",
)


def clean_path(raw: str) -> str:
    path = re.split(r"[?#]", raw.strip(), maxsplit=1)[0]
    return posixpath.normpath("/" + path.lstrip("/"))


def unclear_path(raw: str) -> bool:
    """A spelling the server could read differently from the rules."""
    return any(mark in raw for mark in ("..", "%", "?", "#", "//", "\\", "/./"))


def fill(template: str, values: dict[str, str]) -> str | None:
    if not set(_SLOT.findall(template)) <= set(values):
        return None
    return _SLOT.sub(lambda found: values[found.group(1)], template)


def wrap_body(rule: WritePath, body: dict[str, Any]) -> dict[str, Any]:
    """The body as the API takes it: the fields under body_root, unless they were sent that way."""
    root, static = rule.body_root, rule.static_body or {}
    if not root or not body or isinstance(body.get(root), dict):
        return body
    outside = {key: value for key, value in body.items() if key in static}
    return {**outside, root: {key: value for key, value in body.items() if key not in static}}


def sent_fields(rule: WritePath | None, body: Any) -> dict[str, Any]:
    """The fields a body sets out to change."""
    if not isinstance(body, dict):
        return {}
    if rule and rule.body_root and isinstance(body.get(rule.body_root), dict):
        return dict(body[rule.body_root])
    static = (rule.static_body if rule else None) or {}
    return {key: value for key, value in body.items() if key not in static}


def read_path(rule: WritePath, values: dict[str, str], fields: dict[str, Any]) -> str | None:
    """Where to read the record. {fields} becomes the written fields, for APIs that must be asked for them."""
    mapped = rule.field_map or {}
    names = [mapped[name].field if name in mapped else name for name in fields]
    return fill(rule.read or "", {**values, "fields": quote(",".join(names), safe=",")})


def is_read(company: Any, tool: str, args: dict[str, Any]) -> bool:
    """A call the mapping declares to be a read despite its method."""
    match = match_write(company, tool, args)
    return bool(match and match.rule.read_only)


def match_write(company: Any, tool: str, args: dict[str, Any]) -> PathMatch | None:
    """The mapping for this write. Only company API writes can have one; a DELETE never does."""
    if not is_api_tool(tool):
        return None
    method = str(args.get("method") or "").strip().upper()
    raw = str(args.get("path") or "")
    if unclear_path(raw):
        return None
    if tool == API_TOOL:
        entries = getattr(company, "company_api_write_paths", None)
    else:  # each connection has its own mappings
        connection = find_connection(company, tool)
        entries = connection.write_paths if connection else None
    for entry in entries or []:
        try:
            rule = WritePath.model_validate(entry)
        except ValidationError:
            continue
        if rule.method != method:
            continue
        pieces = _SLOT.split(clean_path(rule.path))
        pattern = "".join(
            f"(?P<{piece}>[^/]+)" if index % 2 else re.escape(piece) for index, piece in enumerate(pieces)
        )
        found = re.fullmatch(pattern, clean_path(raw))
        body = args.get("body")
        other = isinstance(body, dict) and any(
            key in body and body[key] != value for key, value in (rule.static_body or {}).items()
        )
        if found and not other:  # another value for a static field is a different write
            return PathMatch(rule, found.groupdict())
    return None
