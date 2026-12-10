"""Public legal pages, rendered from docs/legal/*.md. No sign-in."""

from __future__ import annotations

import html
import re
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

DOCS = Path(__file__).resolve().parents[2] / "docs" / "legal"
PAGES = {"privacy": "privacy-draft", "terms": "customer-terms-draft", "data-deletion": "data-deletion-draft"}
CONTACT_MARK = "[TO FILL: privacy contact email]"
MENU = {
    "en": (("privacy", "Privacy policy"), ("terms", "Customer data terms"), ("data-deletion", "Data deletion")),
    "he": (("privacy", "מדיניות פרטיות"), ("terms", "תנאי מידע ללקוחות"), ("data-deletion", "מחיקת מידע")),
}
STYLE = (
    "body{margin:0;padding:16px;font:16px/1.6 system-ui,Arial,sans-serif;color:#1c1c1c;background:#fff;"
    "overflow-wrap:anywhere}main,header{max-width:720px;margin:0 auto}h1{font-size:1.6em;line-height:1.3}"
    "h2{font-size:1.15em;margin-top:1.6em}a{color:#0b57d0}nav a{margin-inline-end:12px}ul{padding-inline-start:22px}"
)

router = APIRouter()


def _language(request: Request) -> str:
    asked = (request.query_params.get("lang") or "").lower()
    if asked in MENU:
        return asked
    first = request.headers.get("accept-language", "").split(",")[0].strip().lower()
    return "he" if first.split("-")[0].split(";")[0] in ("he", "iw") else "en"


def _inline(text: str) -> str:
    out = html.escape(text, quote=False)
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)
    return re.sub(r"\[([^\]]+)\]\((/[^)\s\"]*)\)", r'<a href="\2">\1</a>', out)


def _render(markdown: str) -> str:
    """Headings, paragraphs and flat lists: all these documents use."""
    blocks = []
    for block in markdown.split("\n\n"):
        block = block.strip()
        if block.startswith("## "):
            blocks.append(f"<h2>{_inline(block[3:])}</h2>")
        elif block.startswith("# "):
            blocks.append(f"<h1>{_inline(block[2:])}</h1>")
        elif block.startswith("- "):
            items = "".join(f"<li>{_inline(line[2:])}</li>" for line in block.splitlines())
            blocks.append(f"<ul>{items}</ul>")
        elif block:
            blocks.append(f"<p>{_inline(block)}</p>")
    return "\n".join(blocks)


def _page(request: Request, name: str) -> HTMLResponse:
    lang = _language(request)
    source = (DOCS / f"{PAGES[name]}{'.he' if lang == 'he' else ''}.md").read_text(encoding="utf-8")
    source = source[source.index("\n# ") + 1:]  # the draft notice above the title is for the file only
    contact = request.app.state.settings.privacy_contact_email.strip()
    if contact:
        source = source.replace(CONTACT_MARK, contact)
    title = source.split("\n", 1)[0][2:]
    other, label = ("en", "English") if lang == "he" else ("he", "עברית")
    menu = "".join(f'<a href="/{path}?lang={lang}">{text}</a>' for path, text in MENU[lang])
    body = (
        f'<!doctype html>\n<html lang="{lang}" dir="{"rtl" if lang == "he" else "ltr"}">\n<head>\n'
        '<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(title)} · bot-system</title>\n<style>{STYLE}</style>\n</head>\n<body>\n"
        f'<header><p><a href="/{name}?lang={other}" lang="{other}">{label}</a></p><nav>{menu}</nav></header>\n'
        f"<main>\n{_render(source)}\n</main>\n</body>\n</html>\n"
    )
    return HTMLResponse(body, headers={
        "Cache-Control": "public, max-age=3600", "Vary": "Accept-Language", "Content-Language": lang,
    })


@router.api_route("/privacy", methods=["GET", "HEAD"], include_in_schema=False)
async def privacy(request: Request) -> HTMLResponse:
    return _page(request, "privacy")


@router.api_route("/terms", methods=["GET", "HEAD"], include_in_schema=False)
async def terms(request: Request) -> HTMLResponse:
    return _page(request, "terms")


@router.api_route("/data-deletion", methods=["GET", "HEAD"], include_in_schema=False)
async def data_deletion(request: Request) -> HTMLResponse:
    return _page(request, "data-deletion")
