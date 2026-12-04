import httpx
import pytest
import respx

from app.db.models import CustomerSource, SourceItem, SourceSync
from app.db.repositories import enable_customer_sources
from app.knowledge import sync
from app.tools import site_crawl
from tests.conftest import make_settings

SHELL = '<html><head><title>App</title></head><body><div id="root"></div><script src="/app.js"></script></body></html>'
TEXT = "<html><body><article><h1>Opening hours</h1><p>" + "We are open every weekday from nine to five. " * 8 + "</p></article></body></html>"
SITE = "https://shop.example"


@pytest.fixture(autouse=True)
def public(monkeypatch):
    monkeypatch.setattr(site_crawl, "_is_public_url", lambda url: True)


def html(body):
    return httpx.Response(200, html=body)


def xml(tag, *urls):
    child = "sitemap" if tag == "sitemapindex" else "url"
    body = "".join(f"<{child}><loc>{url}</loc></{child}>" for url in urls)
    return httpx.Response(200, text=f"<{tag}>{body}</{tag}>")


@respx.mock
async def test_shell_homepage_falls_back_to_the_sitemap():
    respx.get(f"{SITE}/robots.txt").mock(return_value=httpx.Response(200, text=f"Sitemap: {SITE}/index.xml\n"))
    respx.get(f"{SITE}/index.xml").mock(return_value=xml("sitemapindex", f"{SITE}/pages.xml"))
    respx.get(f"{SITE}/pages.xml").mock(return_value=xml("urlset", f"{SITE}/hours", "https://other.example/x"))
    respx.get(f"{SITE}/hours").mock(return_value=html(TEXT))
    respx.get(SITE).mock(return_value=html(SHELL))
    result = await site_crawl.crawl(SITE, 5)
    assert [page.url for page in result.pages] == [f"{SITE}/hours"]
    assert result.reason == "" and result.listed == 1


@respx.mock
async def test_default_sitemap_and_www_redirect():
    www = "https://www.shop.example"
    respx.get(f"{www}/").mock(return_value=html(SHELL))
    respx.get(f"{www}/robots.txt").mock(return_value=httpx.Response(404))
    respx.get(f"{www}/sitemap.xml").mock(return_value=xml("urlset", f"{SITE}/hours"))
    respx.get(f"{SITE}/hours").mock(return_value=html(TEXT))
    respx.get(SITE).mock(return_value=httpx.Response(301, headers={"location": f"{www}/"}))
    result = await site_crawl.crawl(SITE, 5)
    assert [page.url for page in result.pages] == [f"{SITE}/hours"]


@pytest.mark.parents("acme")
@respx.mock
async def test_website_sync_with_no_pages_is_a_warning_not_ready(session):
    respx.get(SITE).mock(return_value=html(SHELL))
    respx.get(url__startswith=f"{SITE}/").mock(return_value=httpx.Response(404))
    settings = make_settings(company_website_url=SITE)
    result = await sync._sync_source(session, settings, object(), "acme", "website")
    row = await session.get(SourceSync, ("acme", "website"))
    assert row.status == "failed"
    assert "JavaScript app shell" in row.error and "No sitemap" in row.error
    assert result["error"] == row.error


def article(word):
    return "<html><body><article><h1>" + word + "</h1><p>" + f"All about our {word} service for visitors. " * 8 + "</p></article></body></html>"


def entry(name, lastmod="", priority=""):
    extra = (f"<lastmod>{lastmod}</lastmod>" if lastmod else "") + (f"<priority>{priority}</priority>" if priority else "")
    return f"<url><loc>{SITE}/{name}</loc>{extra}</url>"


def site(*entries):
    respx.get(f"{SITE}/robots.txt").mock(return_value=httpx.Response(404))
    respx.get(f"{SITE}/sitemap.xml").mock(return_value=httpx.Response(200, text=f"<urlset>{''.join(entries)}</urlset>"))


@respx.mock
async def test_limit_order_and_skipped_pages():
    site(
        entry("old", "2026-01-01"), entry("hidden", "2026-05-01"), entry("data", "2026-04-01"),
        entry("new", "2026-03-01"), entry("copy", "2026-02-01"), entry("top", priority="0.9"), entry("extra", "2025-01-01"),
    )
    for name in ("old", "new", "top", "extra"):
        respx.get(f"{SITE}/{name}").mock(return_value=html(article(name)))
    respx.get(f"{SITE}/copy").mock(return_value=html(article("new")))
    respx.get(f"{SITE}/hidden").mock(return_value=html('<meta content="noindex, follow" name="robots">' + article("hidden")))
    respx.get(f"{SITE}/data").mock(return_value=httpx.Response(200, json={"a": 1}))
    respx.get(SITE).mock(return_value=html(SHELL))
    result = await site_crawl.crawl(SITE, 3)
    assert [page.url.rsplit("/", 1)[1] for page in result.pages] == ["top", "new", "old"]
    assert result.listed == 7


@pytest.mark.parents("acme")
@respx.mock
async def test_resync_fetches_only_changed_pages(session):
    await enable_customer_sources(session, "acme", ["website"])
    site(entry("a", "2026-01-01"), entry("b", "2026-01-01"), entry("c", "2026-01-01"))
    routes = {name: respx.get(f"{SITE}/{name}").mock(return_value=html(article(name))) for name in "abc"}
    respx.get(SITE).mock(return_value=html(SHELL))
    settings = make_settings(company_website_url=SITE, semantic_search_enabled=False)
    (await session.get(CustomerSource, ("acme", "website"))).page_limit = 2
    await session.commit()

    await sync._sync_source(session, settings, object(), "acme", "website")
    assert [routes[name].call_count for name in "abc"] == [1, 1, 0]
    first = await session.get(SourceItem, ("acme", "website", f"{SITE}/a"))
    summary = first.summary

    site(entry("a", "2026-01-01"), entry("b", "2026-02-02"), entry("c", "2026-01-01"))
    routes["b"].mock(return_value=html(article("changed")))
    result = await sync._sync_source(session, settings, object(), "acme", "website")
    assert [routes[name].call_count for name in "abc"] == [1, 2, 0]
    assert (result["processed"], result["failed"], result["removed"]) == (2, 0, 0)
    row = await session.get(SourceSync, ("acme", "website"))
    assert (row.status, row.processed, row.sitemap_pages) == ("ready", 2, 3)
    assert (await session.get(SourceItem, ("acme", "website", f"{SITE}/a"))).summary == summary
    assert (await session.get(SourceItem, ("acme", "website", f"{SITE}/b"))).item_date == "2026-02-02"
