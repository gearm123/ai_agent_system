import httpx
import pytest
import respx

from app.db.models import SourceSync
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
    pages, reason = await site_crawl.crawl(SITE, 5)
    assert [page.url for page in pages] == [f"{SITE}/hours"]
    assert reason == ""


@respx.mock
async def test_default_sitemap_and_www_redirect():
    www = "https://www.shop.example"
    respx.get(f"{www}/").mock(return_value=html(SHELL))
    respx.get(f"{www}/robots.txt").mock(return_value=httpx.Response(404))
    respx.get(f"{www}/sitemap.xml").mock(return_value=xml("urlset", f"{SITE}/hours"))
    respx.get(f"{SITE}/hours").mock(return_value=html(TEXT))
    respx.get(SITE).mock(return_value=httpx.Response(301, headers={"location": f"{www}/"}))
    pages, _reason = await site_crawl.crawl(SITE, 5)
    assert [page.url for page in pages] == [f"{SITE}/hours"]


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
