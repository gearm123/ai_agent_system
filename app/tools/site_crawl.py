"""Find and read the pages of a company website. Used by the website sync and the live website tools.

Pages come from the site's sitemap (robots.txt, else /sitemap.xml) and from links on the pages read.
No scripts are run: a page whose text only appears after JavaScript is counted as an empty app shell.
"""

from __future__ import annotations

import asyncio
import html
import re
from dataclasses import dataclass
from itertools import zip_longest
from urllib.parse import urldefrag, urljoin, urlparse

import httpx
import trafilatura

from app.tools.web import _is_public_url

HEADERS = {"User-Agent": "bot-system/0.1"}
SITEMAP_LIMIT = 10  # sitemap files read per crawl
ATTEMPTS_PER_PAGE = 6  # page requests allowed for each page wanted
PAGE_BYTES = 1_000_000
SITEMAP_BYTES = 5_000_000
SKIP_EXTENSIONS = (
    ".css", ".js", ".mjs", ".json", ".xml", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp",
    ".svg", ".ico", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".pdf", ".zip", ".gz", ".rar", ".7z",
    ".mp4", ".mov", ".avi", ".webm", ".mkv", ".mp3", ".wav",
)


@dataclass
class Page:
    url: str  # as discovered
    final_url: str  # after redirects
    text: str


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
        response = await client.get(url, headers=HEADERS)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        return None, f"{url} could not be fetched ({type(exc).__name__})"
    if response.status_code >= 400:
        return None, f"{url} answered HTTP {response.status_code}"
    return response, ""


async def _sitemap_pages(client: httpx.AsyncClient, base: str, sites: set[str]) -> list[str]:
    """Page addresses from the sitemap, taking turns between sitemap files so one large file does not fill the sync."""
    robots, _reason = await _get(client, urljoin(base, "/robots.txt"))
    listed = re.findall(r"(?im)^\s*sitemap\s*:\s*(\S+)", robots.text) if robots is not None else []
    queue = [urljoin(base, url) for url in listed] or [urljoin(base, "/sitemap.xml")]
    read: set[str] = set()
    groups: list[list[str]] = []
    while queue and len(read) < SITEMAP_LIMIT:
        url = queue.pop(0)
        if url in read or _site(url) not in sites:
            continue
        read.add(url)
        response, _reason = await _get(client, url)
        if response is None:
            continue
        body = response.content[:SITEMAP_BYTES].decode("utf-8", "ignore")
        found = [
            html.unescape(loc.strip())
            for loc in re.findall(r"<loc>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</loc>", body, re.S)
        ]
        if "<sitemapindex" in body:
            queue.extend(found)
        else:
            groups.append([item for item in found if _site(item) in sites and _is_page_link(item)])
    return [url for turn in zip_longest(*groups) for url in turn if url]


def _is_app_shell(raw: str) -> bool:
    """A page with scripts and next to no text of its own."""
    if "<script" not in raw.lower():
        return False
    body = re.sub(r"(?is)<(head|script|style|noscript|template|form)\b.*?</\1\s*>|<!--.*?-->|<[^>]+>", " ", raw)
    return len(" ".join(body.split())) < 200


async def crawl(base: str, limit: int, parent: str | None = None) -> tuple[list[Page], str]:
    """Up to `limit` pages with text. When there are none, the second value says why."""
    sites = {_site(base)}
    pages: list[Page] = []
    problem = ""
    shells = 0
    empty = 0
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        first, problem = await _get(client, base)
        if first is not None:
            # The configured address may redirect, for example to www or to a new domain.
            sites.add(_site(str(first.url)))
        root = str(first.url) if first is not None else base
        listed = await _sitemap_pages(client, root, sites)
        pending = [base, *listed]
        seen: set[str] = set()
        attempts = 0
        while pending and len(pages) < limit and attempts < limit * ATTEMPTS_PER_PAGE:
            url = pending.pop(0)
            if url in seen or _site(url) not in sites:
                continue
            seen.add(url)
            if url == base:
                response = first
            elif parent and parent not in url:
                continue
            else:
                attempts += 1
                response, reason = await _get(client, url)
                problem = problem or reason
            if response is None or _site(str(response.url)) not in sites:
                continue
            if "html" not in response.headers.get("content-type", "text/html").lower():
                continue
            raw = response.content[:PAGE_BYTES]
            decoded = raw.decode("utf-8", "ignore")
            final = str(response.url)
            for link in re.findall(r'href=["\']([^"\']+)', decoded):
                joined = urldefrag(urljoin(final, html.unescape(link))).url
                if joined not in seen and _is_page_link(joined):
                    pending.append(joined)
            if parent and parent not in url:
                continue
            text = trafilatura.extract(raw, url=final) or ""
            if text.strip():
                pages.append(Page(url, final, text))
            elif _is_app_shell(decoded):
                shells += 1
            else:
                empty += 1
    if pages:
        return pages, ""
    sitemap = f"The sitemap lists {len(listed)} pages." if listed else "No sitemap with pages was found."
    if shells:
        why = (
            f"{shells} of the pages read are empty JavaScript app shells: the text appears only after scripts run, "
            "and this server has no browser (Playwright with Chromium) to render them. "
            "Serve pre-rendered pages and list them in sitemap.xml."
        )
    elif empty:
        why = f"{empty} pages were read but none had readable text."
    else:
        why = f"{problem or 'No page could be read'}."
    return [], f"No pages found. {why} {sitemap}"
