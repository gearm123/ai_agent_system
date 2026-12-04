"""Company API settings proposed from API docs. Nothing here stores anything, and no secret is ever taken.

An OpenAPI or Swagger document is read by the rules below. Any other text goes to the setup helper,
whose answer is checked against the same rules and marked for review.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura
import yaml
from pydantic import BaseModel, ValidationError

from app.core.write_paths import WritePath
from app.tools.web import _is_public_url

MAX_DOC_BYTES = 3_000_000
MAX_AI_CHARS = 120_000
MAX_ENDPOINTS = 60
MAX_GUIDE_CHARS = 20_000
METHODS = ("get", "post", "put", "patch", "delete")
READ_WORDS = {"search", "query", "find", "lookup"}

_AUTH = re.compile(r"bearer|basic|none|(header|query):[A-Za-z0-9_\-]+")
_SECRET = re.compile(
    r"(?<=[Bb]earer )[A-Za-z0-9._\-+/=]{16,}"
    r"|\b(?:sk|pk|rk|pat|ghp|xoxb|xoxp)[-_][A-Za-z0-9_\-]{12,}"
    r"|\bAIza[A-Za-z0-9_\-]{20,}"
    r"|\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+"
    r"|\b(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[a-z])(?=[A-Za-z0-9]*[A-Z])[A-Za-z0-9]{32,}\b"
)


class ImportRejected(ValueError):
    """The docs, or the helper's answer, cannot be turned into settings. The message is for the admin."""


class AiWritePath(BaseModel):
    method: str
    path: str
    read: str | None = None
    delete: str | None = None
    body_root: str | None = None
    read_only: bool | None = None


class AiProposal(BaseModel):
    """What the setup helper must answer with. There is no field for a secret."""

    base_url: str
    auth: str
    guide: str
    allowed_paths: list[str]
    write_paths: list[AiWritePath]


AI_PROMPT = """Propose connection settings for the API described in the documentation below.
- base_url: the absolute http(s) address that all paths are added to.
- auth: exactly one of bearer, basic, none, header:<HeaderName>, query:<param>. Never include a key, token or password.
- allowed_paths: path prefixes the assistant may call, without {placeholders}, never "/".
- write_paths: only for calls the documentation states. An update: method PATCH or PUT, path with {id}, read = the GET path of the same record.
  A create: method POST, delete = the DELETE path of the created record, written <path>/{id}. A search done by POST: read_only true, no read or delete.
  body_root: the key that wraps the fields in the request body, when there is one.
- guide: a short plain-text guide to the endpoints, parameters, body shapes and how ids are used. Placeholders instead of any real key or token.

Documentation:
"""


async def fetch_docs(url: str) -> str:
    current = url.strip()
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            for _ in range(4):
                if not await asyncio.to_thread(_is_public_url, current):
                    raise ImportRejected("That URL is not allowed.")
                async with client.stream("GET", current, headers={"User-Agent": "bot-system/0.1"}) as response:
                    if response.is_redirect and response.headers.get("location"):
                        current = urljoin(current, response.headers["location"])
                        continue
                    if response.status_code >= 400:
                        raise ImportRejected(f"The URL returned {response.status_code}.")
                    raw = b""
                    async for chunk in response.aiter_bytes():
                        raw += chunk
                        if len(raw) > MAX_DOC_BYTES:
                            raise ImportRejected("The document is too large.")
                    text = raw.decode(response.encoding or "utf-8", errors="replace")
                    if text.lstrip()[:1] == "<":
                        text = trafilatura.extract(text, url=current) or ""
                    return text
    except httpx.HTTPError as error:
        raise ImportRejected("The URL could not be read.") from error
    raise ImportRejected("Too many redirects.")


def load_spec(text: str) -> dict | None:
    """The document, when it is OpenAPI or Swagger in JSON or YAML."""
    try:
        found = json.loads(text)
    except ValueError:
        try:
            found = yaml.safe_load(text)
        except (yaml.YAMLError, ValueError, RecursionError):
            return None
    if not isinstance(found, dict) or not isinstance(found.get("paths"), dict):
        return None
    version = str(found.get("openapi") or found.get("swagger") or "")
    return found if version.startswith(("2", "3")) else None


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _items(value: Any) -> list:
    return value if isinstance(value, list) else []


def _deref(spec: dict, node: Any) -> dict:
    for _ in range(10):
        ref = _dict(node).get("$ref")
        if not isinstance(ref, str) or not ref.startswith("#/"):
            break
        node = spec
        for part in ref[2:].split("/"):
            node = _dict(node).get(part.replace("~1", "/").replace("~0", "~"))
    return _dict(node)


def _path(raw: str) -> str:
    """Placeholders as the write rules read them: letters, digits and underscores."""
    return re.sub(r"\{([^{}]*)\}", lambda found: "{" + re.sub(r"\W", "_", found.group(1)) + "}", "/" + raw.strip().lstrip("/"))


def operations(spec: dict) -> list[dict]:
    found = []
    for raw, item in spec["paths"].items():
        item = _deref(spec, item)
        for method in METHODS:
            if not isinstance(item.get(method), dict):
                continue
            op = item[method]
            tags = _items(op.get("tags"))
            path = _path(str(raw))
            found.append({
                "method": method.upper(), "path": path, "tag": str(tags[0]) if tags else path.split("/")[1],
                "summary": " ".join(str(op.get("summary") or "").split())[:160],
                "op": op, "shared": _items(item.get("parameters")),
            })
    return found


def outline(found: list[dict]) -> list[dict]:
    return [{key: row[key] for key in ("method", "path", "tag", "summary")} for row in found]


def _base_url(spec: dict, source_url: str) -> str:
    if spec.get("swagger"):
        source = urlparse(source_url)
        host = str(spec.get("host") or source.netloc)
        schemes = _items(spec.get("schemes")) or [source.scheme or "https"]
        scheme = "https" if "https" in schemes else str(schemes[0])
        url = f"{scheme}://{host}{spec.get('basePath') or ''}" if host else ""
    else:
        servers = _items(spec.get("servers"))
        server = _dict(servers[0]) if servers else {}
        url = str(server.get("url") or "")
        for name, variable in _dict(server.get("variables")).items():
            url = url.replace("{" + str(name) + "}", str(_dict(variable).get("default") or ""))
        if source_url:
            url = urljoin(source_url, url or "/")
    return _clean_base(url)


def _clean_base(url: str) -> str:
    """An absolute http(s) address without credentials, query or fragment; otherwise nothing."""
    parsed = urlparse(url.strip())
    host = parsed.netloc.rsplit("@", 1)[-1]
    if parsed.scheme not in {"http", "https"} or not host or any(mark in host for mark in "{} "):
        return ""
    return f"{parsed.scheme}://{host}{parsed.path}".rstrip("/")


def _auth(spec: dict, warnings: list[str]) -> str:
    schemes = _dict(spec.get("securityDefinitions") if spec.get("swagger") else _dict(spec.get("components")).get("securitySchemes"))
    wanted = [name for entry in _items(spec.get("security")) for name in _dict(entry)]
    for name in [*wanted, *schemes]:
        scheme = _deref(spec, schemes.get(name))
        kind = scheme.get("type")
        style = ""
        if kind == "basic" or (kind == "http" and str(scheme.get("scheme")).lower() == "basic"):
            style = "basic"
        elif kind == "http" and str(scheme.get("scheme")).lower() == "bearer":
            style = "bearer"
        elif kind in {"oauth2", "openIdConnect"}:
            style = "bearer"
            warnings.append("The API uses OAuth. Paste a long-lived access token as the secret, if the API gives one.")
        elif kind == "apiKey" and scheme.get("in") in {"header", "query"}:
            style = f"{scheme['in']}:{scheme.get('name')}"
        if _AUTH.fullmatch(style):
            return style
    warnings.append("No supported auth style was found in the document. Check it.")
    return "none"


def _body_schema(spec: dict, row: dict) -> dict:
    if spec.get("swagger"):
        for parameter in _parameters(spec, row):
            if parameter.get("in") == "body":
                return _deref(spec, parameter.get("schema"))
        return {}
    return _content_schema(spec, _deref(spec, row["op"].get("requestBody")))


def _content_schema(spec: dict, node: dict) -> dict:
    content = _dict(node.get("content"))
    media = content.get("application/json") or next(iter(content.values()), None)
    return _deref(spec, _dict(media).get("schema") or node.get("schema"))


def _properties(spec: dict, schema: dict, depth: int = 0) -> dict:
    found = dict(_dict(schema.get("properties")))
    if depth < 4:
        for part in _items(schema.get("allOf")):
            found.update(_properties(spec, _deref(spec, part), depth + 1))
    return found


def _wrapper(spec: dict, schema: dict) -> str | None:
    """The one key a body or record is wrapped in, when the schema is only that object."""
    properties = _properties(spec, schema)
    if len(properties) != 1:
        return None
    name, value = next(iter(properties.items()))
    value = _deref(spec, value)
    return str(name) if value.get("type") == "object" or _properties(spec, value) else None


def _shape(spec: dict, schema: dict, depth: int = 0) -> str:
    """Field names and types only: examples and defaults are never copied."""
    schema = _deref(spec, schema)
    properties = _properties(spec, schema)
    if properties and depth < 3:
        required = set(map(str, _items(schema.get("required"))))
        fields = [
            f"{name}{'*' if str(name) in required else ''}: {_shape(spec, value, depth + 1)}"
            for name, value in list(properties.items())[:25]
        ]
        return "{" + ", ".join(fields) + (", ..." if len(properties) > 25 else "") + "}"
    if schema.get("type") == "array":
        return "[" + (_shape(spec, schema.get("items"), depth + 1) if depth < 3 else "") + "]"
    return str(schema.get("type") or "object")


def _parameters(spec: dict, row: dict) -> list[dict]:
    found = {}
    for entry in [*row["shared"], *_items(row["op"].get("parameters"))]:
        parameter = _deref(spec, entry)
        found[(parameter.get("in"), parameter.get("name"))] = parameter
    return list(found.values())


def _guide(spec: dict, rows: list[dict], auth: str) -> str:
    title = " ".join(str(_dict(spec.get("info")).get("title") or "Company API").split())[:120]
    lines = [f"{title}. Paths are added to the base URL. * marks a required field.",
             "Find a record's id with a list or search call before reading, updating or deleting it; never use a name as an id."]
    tag = None
    for row in sorted(rows, key=lambda item: item["tag"]):
        if row["tag"] != tag:
            tag = row["tag"]
            lines += ["", f"{tag}:"]
        lines.append(f"- {row['method']} {row['path']}" + (f" - {row['summary']}" if row["summary"] else ""))
        query = [
            f"{item.get('name')}{'*' if item.get('required') else ''}"
            for item in _parameters(spec, row)
            if item.get("in") == "query" and auth != f"query:{item.get('name')}"
        ]
        if query:
            lines.append(f"  params: {', '.join(query[:20])}")
        body = _body_schema(spec, row)
        if body:
            lines.append(f"  body: {_shape(spec, body)[:600]}")
    return "\n".join(lines)


def _prefixes(paths: list[str], warnings: list[str]) -> list[str]:
    """Allowed paths match by prefix and have no placeholders, so a path is cut before its first one."""
    cut = set()
    for path in paths:
        prefix = path.split("{", 1)[0]
        if prefix != path:
            prefix = prefix.rsplit("/", 1)[0]
        prefix = prefix.rstrip("/")
        if not prefix:
            warnings.append(f"{path} has no fixed first part, so it was not allowed.")
            continue
        if "{" in path and "}/" in path:
            warnings.append(f"Allowing {path} allows everything under {prefix}.")
        cut.add(prefix)
    return sorted(item for item in cut if not any(item.startswith(other + "/") for other in cut))


def _write_paths(spec: dict, rows: list[dict], every: list[dict], warnings: list[str]) -> list[dict]:
    known = {(row["method"], row["path"]): row for row in every}
    found = []
    for row in rows:
        method, path = row["method"], row["path"]
        if method not in {"POST", "PUT", "PATCH"}:
            continue
        rule: dict[str, Any] = {"method": method, "path": path}
        words = set(re.split(r"[^a-z]+", path.rstrip("/").rsplit("/", 1)[-1].lower()))
        operation = str(row["op"].get("operationId") or "").lower()
        if method == "POST" and (words & READ_WORDS or operation.startswith(("search", "query"))):
            found.append({**rule, "read_only": True})
            continue
        if method == "POST":
            child = re.compile(re.escape(path.rstrip("/")) + r"/\{\w+\}")
            if not any(verb == "DELETE" and child.fullmatch(other) for verb, other in known):
                warnings.append(f"{method} {path} has no matching delete, so it waits for approval.")
                continue
            rule["delete"] = path.rstrip("/") + "/{id}"
        else:
            read = known.get(("GET", path))
            if read is None:
                warnings.append(f"{method} {path} has no GET on the same path, so it waits for approval.")
                continue
            rule["read"] = path
        root = _wrapper(spec, _body_schema(spec, row))
        if root:
            rule["body_root"] = root
        if method != "POST":
            responses = {str(key): value for key, value in _dict(known[("GET", path)]["op"].get("responses")).items()}
            read_root = _wrapper(spec, _content_schema(spec, _deref(spec, responses.get("200"))))
            if read_root and read_root != root:
                rule["read_root"] = read_root
        found.append(rule)
    return found


def _checked(proposal: dict) -> dict:
    """The same rules for a parsed and a proposed config."""
    try:
        rules = [WritePath.model_validate(item).model_dump(exclude_none=True) for item in proposal["write_paths"]]
    except ValidationError as error:
        raise ImportRejected(f"A write path is not valid: {error.errors()[0]['msg']}") from error
    if not _AUTH.fullmatch(proposal["auth"]):
        raise ImportRejected("The auth style is not one that is supported.")
    for path in proposal["allowed_paths"]:
        if not path.startswith("/") or not path.strip("/") or any(mark in path for mark in ("{", "..", "?", " ")):
            raise ImportRejected(f"Not a usable allowed path: {path[:100]}")
    return {**proposal, "write_paths": rules, "guide": _SECRET.sub("<secret>", proposal["guide"])[:MAX_GUIDE_CHARS]}


def propose(spec: dict, tags: list[str], paths: list[str], source_url: str = "") -> tuple[dict, list[str]]:
    every = operations(spec)
    wanted = {_path(item) for item in paths}
    rows = [row for row in every if row["tag"] in tags or row["path"] in wanted]
    if not rows:
        raise ImportRejected("Pick at least one tag or path.")
    if len(rows) > MAX_ENDPOINTS:
        raise ImportRejected(f"{len(rows)} endpoints are selected. Pick at most {MAX_ENDPOINTS}.")
    warnings: list[str] = []
    auth = _auth(spec, warnings)
    base = _base_url(spec, source_url)
    if not base:
        warnings.append("The document gives no absolute base URL. Fill it in.")
    proposal = _checked({
        "base_url": base, "auth": auth, "guide": _guide(spec, rows, auth),
        "allowed_paths": _prefixes([row["path"] for row in rows], warnings),
        "write_paths": _write_paths(spec, rows, every, warnings),
    })
    return proposal, warnings


async def ask_helper(gemini: Any, model: str, text: str) -> tuple[dict, list[str]]:
    warnings = ["AI-proposed, review every field before applying."]
    if len(text) > MAX_AI_CHARS:
        warnings.append("The text is long; only the first part was read.")
    try:
        answer = await gemini.structured_extract(model=model, prompt=AI_PROMPT + text[:MAX_AI_CHARS], schema=AiProposal)
        found = AiProposal.model_validate(answer)
    except ValueError as error:  # not JSON, or not the schema
        raise ImportRejected("The setup helper's answer was not valid. Try again, or fill the fields by hand.") from error
    proposal = found.model_dump(exclude_none=True)
    proposal["base_url"] = _clean_base(proposal["base_url"])
    if not proposal["base_url"]:
        warnings.append("No usable base URL was proposed. Fill it in.")
    return _checked(proposal), warnings
