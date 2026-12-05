"""Find and read the pages of a company website. Used by the website sync and the live website tools.

Pages come from the site's sitemap (robots.txt, else /sitemap.xml) and from links on the pages read.
Sitemap pages are read by priority, then newest lastmod. Duplicates, non-HTML and noindex pages are skipped.
No scripts are run: a page whose text only appears after JavaScript is counted as an empty app shell.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import re
from dataclasses import dataclass
from itertools import zip_longest
from urllib.parse import urldefrag, urljoin, urlparse

import httpx
import trafilatura
from trafilatura.meta import reset_caches

from app.tools.web import _is_public_url

HEADERS = {"User-Agent": "bot-system/0.1"}
SITEMAP_LIMIT = 50  # sitemap files read per crawl
ATTEMPTS_PER_PAGE = 3  # page requests allowed for each page wanted, plus SPARE_ATTEMPTS
SPARE_ATTEMPTS = 30
GONE = (404, 410)
PAGE_BYTES = 1_000_000
SITEMAP_BYTES = 5_000_000
DOWNLOAD_BYTES = 15 * 1024 * 1024  # a larger response is dropped
MEDIA_TYPES = ("image/", "video/", "audio/", "application/pdf", "application/zip")
SKIP_EXTENSIONS = (
    ".css", ".js", ".mjs", ".json", ".xml", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp",
    ".svg", ".ico", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".pdf", ".zip", ".gz", ".rar", ".7z",
    ".mp4", ".mov", ".avi", ".webm", ".mkv", ".mp3", ".wav",
)


@dataclass
class Page:
    url: str  # as discovered
    final_url: str  # after redirects
    text: str = ""
    lastmod: str = ""
    unchanged: bool = False  # same lastmod as the last sync, so not fetched again
    error: str = ""  # a page read before that could not be fetched this time


@dataclass
class Known:
    """A page stored by an earlier sync."""

    lastmod: str = ""
    digest: str = ""  # sha256 of its text
    complete: bool = False  # fully analyzed, so an unchanged lastmod means nothing to redo


@dataclass
class Crawl:
    pages: list[Page]
    reason: str = ""  # why there are no pages
    listed: int = 0  # pages in the sitemap


def _key(url: str) -> tuple[str, str, str]:
    """One page, however its address is spelled."""
    parsed = urlparse(url)
    return _site(url), parsed.path.rstrip("/"), parsed.query


def _noindex(response: httpx.Response, raw: str) -> bool:
    values = [response.headers.get("x-robots-tag", "")]
    for tag in re.findall(r"(?is)<meta\b[^>]*>", raw):
        if re.search(r"""(?i)\bname\s*=\s*["']?(robots|googlebot)\b""", tag):
            values.extend(re.findall(r"""(?is)\bcontent\s*=\s*["']([^"']*)""", tag))
    return any(re.search(r"(?i)\b(noindex|none)\b", value) for value in values)


def _tag(block: str, name: str) -> str:
    found = re.search(rf"<{name}>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</{name}>", block, re.S)
    return html.unescape(found.group(1).strip()) if found else ""


def _priority(value: str) -> float:
    try:
        return float(value)
    except ValueError:
        return 0.5  # the sitemap default


def _site(url: str) -> str:
    """The host without a leading www, so both spellings are one site."""
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def _is_page_link(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and not parsed.path.lower().endswith(SKIP_EXTENSIONS)


async def _get(client: httpx.AsyncClient, url: str) -> tuple[httpx.Response | None, str]:
    """The response, or None and the reason it could not be had."""
    if not await asyncio.to_thread(_is_public_url, url):
        return None, f"{url} is not a reachable public address"
    try:
        async with client.stream("GET", url, headers=HEADERS) as response:
            if response.status_code >= 400:
                return None, f"{url} answered HTTP {response.status_code}"
            body = bytearray()
            # Media is never downloaded: the caller sees its type and an empty body.
            if not response.headers.get("content-type", "").lower().startswith(MEDIA_TYPES):
                declared = response.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > DOWNLOAD_BYTES:
                    return None, f"{url} is too large to read"
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > DOWNLOAD_BYTES:
                        return None, f"{url} is too large to read"
            response._content = bytes(body)  # what aread() stores, so .content and .text work
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        return None, f"{url} could not be fetched ({type(exc).__name__})"
    return response, ""


async def _sitemap_pages(client: httpx.AsyncClient, base: str, sites: set[str]) -> dict[str, str]:
    """Page address to lastmod, in reading order.

    Higher priority comes first, then newer lastmod. Ties take turns between sitemap files,
    so one large file does not fill the sync.
    """
    robots, _reason = await _get(client, urljoin(base, "/robots.txt"))
    listed = re.findall(r"(?im)^\s*sitemap\s*:\s*(\S+)", robots.text) if robots is not None else []
    queue = [urljoin(base, url) for url in listed] or [urljoin(base, "/sitemap.xml")]
    read: set[str] = set()
    groups: list[list[tuple[str, str, float]]] = []
    while queue and len(read) < SITEMAP_LIMIT:
        url = queue.pop(0)
        if url in read or _site(url) not in sites:
            continue
        read.add(url)
        response, _reason = await _get(client, url)
        if response is None:
            continue
        body = response.content[:SITEMAP_BYTES].decode("utf-8", "ignore")
        if "<sitemapindex" in body:
            queue.extend(_tag(block, "loc") for block in re.findall(r"<sitemap>(.*?)</sitemap>", body, re.S))
            continue
        entries = []
        for block in re.findall(r"<url>(.*?)</url>", body, re.S):
            loc = _tag(block, "loc")
            if _site(loc) in sites and _is_page_link(loc):
                entries.append((loc, _tag(block, "lastmod")[:40], _priority(_tag(block, "priority"))))
        groups.append(entries)
    ordered = [entry for turn in zip_longest(*groups) for entry in turn if entry]
    ordered.sort(key=lambda entry: entry[1], reverse=True)
    ordered.sort(key=lambda entry: entry[2], reverse=True)
    pages: dict[str, str] = {}
    keys: set[tuple[str, str, str]] = set()
    for loc, lastmod, _rank in ordered:
        if _key(loc) not in keys:
            keys.add(_key(loc))
            pages[loc] = lastmod
    return pages


def _is_app_shell(raw: str) -> bool:
    """A page with scripts and next to no text of its own."""
    if "<script" not in raw.lower():
        return False
    body = re.sub(r"(?is)<(head|script|style|noscript|template|form)\b.*?</\1\s*>|<!--.*?-->|<[^>]+>", " ", raw)
    return len(" ".join(body.split())) < 200


async def crawl(base: str, limit: int, parent: str | None = None, known: dict[str, Known] | None = None) -> Crawl:
    """Up to `limit` pages with text. With `known`, pages whose lastmod has not changed are not fetched."""
    try:
        return await _crawl(base, limit, parent, known)
    finally:
        reset_caches()  # trafilatura and its helpers keep page data in module caches


async def _crawl(base: str, limit: int, parent: str | None, known: dict[str, Known] | None) -> Crawl:
    known = known or {}
    sites = {_site(base)}
    pages: list[Page] = []
    problem = ""
    shells = 0
    empty = 0
    hidden = 0
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        first, problem = await _get(client, base)
        if first is not None:
            # The configured address may redirect, for example to www or to a new domain.
            sites.add(_site(str(first.url)))
        root = str(first.url) if first is not None else base
        listed = await _sitemap_pages(client, root, sites)
        # Pages read before are visited again, so one found only through a link is not lost.
        pending = [base, *listed, *known]
        seen: set[tuple[str, str, str]] = set()
        finals: set[tuple[str, str, str]] = set()
        digests: set[str] = set()
        attempts = 0
        while pending and len(pages) < limit and attempts < limit * ATTEMPTS_PER_PAGE + SPARE_ATTEMPTS:
            url = pending.pop(0)
            if _key(url) in seen or _site(url) not in sites:
                continue
            seen.add(_key(url))
            if url != base and parent and parent not in url:
                continue
            lastmod = listed.get(url, "")
            stored = known.get(url)
            if url == base:
                response = first
            elif stored and stored.complete and lastmod and stored.lastmod == lastmod:
                if stored.digest not in digests:
                    digests.add(stored.digest)
                    finals.add(_key(url))
                    pages.append(Page(url, url, lastmod=lastmod, unchanged=True))
                continue
            else:
                attempts += 1
                response, reason = await _get(client, url)
                problem = problem or reason
                if response is None and stored and not any(reason.endswith(f"HTTP {code}") for code in GONE):
                    pages.append(Page(url, url, lastmod=lastmod, error=reason))
            if response is None or _site(str(response.url)) not in sites:
                continue
            if "html" not in response.headers.get("content-type", "text/html").lower():
                continue
            raw = response.content[:PAGE_BYTES]
            decoded = raw.decode("utf-8", "ignore")
            final = str(response.url)
            for link in re.findall(r'href=["\']([^"\']+)', decoded):
                joined = urldefrag(urljoin(final, html.unescape(link))).url
                if _key(joined) not in seen and _is_page_link(joined):
                    pending.append(joined)
            if parent and parent not in url:
                continue
            if _noindex(response, decoded):
                hidden += 1
                continue
            text = trafilatura.extract(raw, url=final) or ""
            if not text.strip():
                if _is_app_shell(decoded):
                    shells += 1
                else:
                    empty += 1
                continue
            digest = hashlib.sha256(text.encode()).hexdigest()
            if _key(final) in finals or digest in digests:
                continue
            finals.add(_key(final))
            digests.add(digest)
            pages.append(Page(url, final, text, lastmod=lastmod))
    if any(not page.error for page in pages):
        return Crawl(pages, listed=len(listed))
    sitemap = f"The sitemap lists {len(listed)} pages." if listed else "No sitemap with pages was found."
    if shells:
        why = (
            f"{shells} of the pages read are empty JavaScript app shells: the text appears only after scripts run, "
            "and this server has no browser (Playwright with Chromium) to render them. "
            "Serve pre-rendered pages and list them in sitemap.xml."
        )
    elif empty:
        why = f"{empty} pages were read but none had readable text."
    elif hidden:
        why = f"{hidden} pages were read and all are marked noindex."
    else:
        why = f"{problem or 'No page could be read'}."
    return Crawl([], f"No pages found. {why} {sitemap}", len(listed))
