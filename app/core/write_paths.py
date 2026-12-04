"""Which company API writes can be undone: the configured mapping from a write path to its read or delete path."""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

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

    @model_validator(mode="after")
    def _check(self) -> "WritePath":
        self.method = self.method.strip().upper()
        if self.method not in {"POST", "PUT", "PATCH"}:
            raise ValueError("method must be POST, PUT or PATCH")
        if bool(self.read) == bool(self.delete):
            raise ValueError("give either read or delete")
        if self.delete and self.method != "POST":
            raise ValueError("delete is only for a POST that creates a record")
        if self.read and not set(_SLOT.findall(self.read)) <= set(_SLOT.findall(self.path)):
            raise ValueError("read uses a name that path does not have")
        return self


@dataclass
class PathMatch:
    rule: WritePath
    values: dict[str, str]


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


def match_write(company: Any, tool: str, args: dict[str, Any]) -> PathMatch | None:
    """The mapping for this write. Only company API writes can have one; a DELETE never does."""
    if tool != "company_api_request":
        return None
    method = str(args.get("method") or "").strip().upper()
    raw = str(args.get("path") or "")
    if unclear_path(raw):
        return None
    for entry in getattr(company, "company_api_write_paths", None) or []:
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
