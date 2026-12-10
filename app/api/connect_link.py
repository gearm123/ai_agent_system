"""The link a customer opens to connect their own Google, Microsoft, Facebook, Slack or MCP server account, without signing in to the staff app.

The URL is signed, names one company, expires, and works only while its id is the one stored for that
company. Making the link, and the platform admin checks around it, keep our own accounts off a customer.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timezone
from html import escape
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import slack
from app.companies import seal_token
from app.connectors import mcp_client, mcp_oauth
from app.db.models import Customer, CustomerConfig, McpServer, User, utcnow
from app.db.repositories import enable_customer_sources, save_connection
from app.deps import get_session
from app.oauth.facebook import consent_url as facebook_consent_url
from app.oauth.flow import (
    GOOGLE,
    MICROSOFT,
    PLATFORM_SOURCES,
    PLATFORMS,
    consent_url,
    exchange_code,
    read_state,
    sign_state,
)
from app.staff.access import is_member
from app.staff.sessions import SESSION_COOKIE, session_from_token

router = APIRouter()
LINK_DAYS = 7
FACEBOOK = "facebook"  # its consent and Page choice are in app/oauth/facebook.py and app/api/facebook_connect.py
SLACK = "slack"  # the platform's Slack app; Slack comes back to app/api/slack.py
WHATSAPP = "whatsapp"  # Meta's Embedded Signup runs in the link page; app/api/whatsapp_signup.py finishes it
LINKED = (*PLATFORMS, FACEBOOK, SLACK, WHATSAPP)
MCP = "mcp_"  # followed by an McpServer id: one link per server
MCP_STATE = "mcp"
MCP_APPS = ("the {server} tools", "לכלים של {server}")

PROVIDER = {GOOGLE: "Google", MICROSOFT: "Microsoft", FACEBOOK: "Facebook", SLACK: "Slack", WHATSAPP: "WhatsApp"}
APPS = {
    GOOGLE: ("Drive and Gmail", "ל-Drive ול-Gmail"),
    MICROSOFT: (
        "Outlook mail and calendar, and OneDrive and Excel files",
        "לדואר וליומן של Outlook, ול-OneDrive ולקובצי Excel",
    ),
    FACEBOOK: ("Messenger and Instagram messages", "להודעות במסנג׳ר ובאינסטגרם"),
    SLACK: ("the assistant in Slack", "לעוזר ב-Slack"),
    WHATSAPP: ("WhatsApp messages", "להודעות בוואטסאפ"),
}
TEXT = {
    "title": ("Connect your {provider} account", "חיבור חשבון {provider}"),
    "explain": (
        "This connects {apps} for {name}. Sign in with the account that belongs to {name}.",
        "החיבור מאפשר גישה {apps} עבור {name}. התחברו עם החשבון ששייך ל-{name}.",
    ),
    "go": ("Continue with {provider}", "המשך עם {provider}"),
    "connect": ("Connect with Facebook", "התחברות עם Facebook"),
    "pick": ("Choose the Facebook Page", "בחרו את דף הפייסבוק"),
    "use": ("Connect this Page", "חיבור הדף"),
    "nopages": (
        "No Facebook Page was found. Open the link again and allow access to the Page.",
        "לא נמצא דף פייסבוק. פתחו שוב את הקישור ואשרו גישה לדף.",
    ),
    "taken": ("This Page is already connected to another company.", "הדף הזה כבר מחובר לחברה אחרת."),
    "slack_taken": (
        "This Slack workspace is already connected to another company.",
        "סביבת העבודה הזו ב-Slack כבר מחוברת לחברה אחרת.",
    ),
    "done": ("Connected, thank you", "החיבור בוצע, תודה"),
    "close": ("You can close this page.", "אפשר לסגור את הדף."),
    "invalid": (
        "This link is not valid any more. Ask for a new one.",
        "הקישור אינו תקף עוד. בקשו קישור חדש.",
    ),
    "admin": (
        "You are signed in as a platform admin. Send this link to the customer; do not use it yourself.",
        "אתם מחוברים כמנהלי הפלטפורמה. שלחו את הקישור ללקוח; אל תשתמשו בו בעצמכם.",
    ),
    "ours": (
        "This {provider} account belongs to a platform admin, so it was not connected. Sign in with the customer's account.",
        "חשבון {provider} הזה שייך למנהל הפלטפורמה ולכן לא חובר. התחברו עם החשבון של הלקוח.",
    ),
    "failed": (
        "{provider} was not connected. Open the link again to retry.",
        "{provider} לא חובר. פתחו שוב את הקישור כדי לנסות.",
    ),
}


def _known(platform: str) -> bool:
    return platform in LINKED or platform.startswith(MCP)


def _key(platform: str) -> str:
    return f"{platform}_link"  # in CustomerConfig.onboarding: google_link, microsoft_link


def _sign(secret: str, platform: str, body: str) -> str:
    # The platform is part of what is signed, so a Google link never opens a Microsoft page.
    return hmac.new(secret.encode(), f"{platform}-link:{body}".encode(), hashlib.sha256).hexdigest()


def _token(secret: str, platform: str, company_id: str, link: dict) -> str:
    raw = json.dumps([company_id, link["id"], link["exp"]], separators=(",", ":")).encode().hex()
    return f"{raw}.{_sign(secret, platform, raw)}"


def _stored(config: CustomerConfig | None, platform: str) -> dict | None:
    """The company's link for this platform, while it has not expired or been revoked."""
    link = ((config.onboarding if config else None) or {}).get(_key(platform))
    return link if link and link["exp"] > time.time() else None


async def read_link(session: AsyncSession, secret: str, token: str, platform: str = GOOGLE) -> tuple[str, str] | None:
    """The company and link id of a token that is signed by us, current and not revoked."""
    raw, _, digest = token.partition(".")
    if not _known(platform) or not secret or not hmac.compare_digest(_sign(secret, platform, raw).encode(), digest.encode()):
        return None
    company_id, link_id, expires = json.loads(bytes.fromhex(raw))
    link = _stored(await session.get(CustomerConfig, company_id), platform)
    if expires <= time.time() or link is None or link["id"] != link_id:
        return None
    return company_id, link_id


def link_state(settings, config: CustomerConfig | None, platform: str = GOOGLE) -> dict:
    link = _stored(config, platform)
    if link is None or not settings.api_key:
        return {"url": "", "expires_at": ""}
    base = (settings.public_base_url or "http://127.0.0.1:8000").rstrip("/")
    return {
        "url": f"{base}/connect/{platform}/{_token(settings.api_key, platform, config.customer_id, link)}",
        "expires_at": datetime.fromtimestamp(link["exp"], timezone.utc).isoformat(),
    }


def set_link(config: CustomerConfig, keep: bool, platform: str = GOOGLE) -> None:
    """Keep the current link or make one; keep=False revokes."""
    data = dict(config.onboarding or {})
    if not keep:
        data.pop(_key(platform), None)
    elif _stored(config, platform) is None:
        data[_key(platform)] = {"id": secrets.token_urlsafe(18), "exp": int(time.time()) + LINK_DAYS * 86400}
    config.onboarding = data


def _hebrew(request: Request) -> bool:
    return request.headers.get("accept-language", "").strip().lower().startswith("he")


def _page(
    request: Request, key: str, name: str = "", go: str = "", status: int = 200, platform: str = GOOGLE, form: str = "",
    server: str = "",
) -> HTMLResponse:
    at = 1 if _hebrew(request) else 0

    def say(item: str) -> str:
        provider = PROVIDER.get(platform) or server or "MCP"
        apps = APPS[platform][at] if platform in APPS else MCP_APPS[at].format(server=provider)
        return escape(TEXT[item][at].format(name=name, provider=provider, apps=apps))

    if key == "explain":
        label = say("connect" if platform == FACEBOOK else "go")
        body = f'<h1>{say("title")}</h1><p>{say("explain")}</p><p><a href="{escape(go)}">{label}</a></p>'
    elif key == "pick":  # the caller escapes the form
        body = f'<h1>{say("pick")}</h1>{form}<p><button form="pick">{say("use")}</button></p>'
    elif key == "done":
        body = f'<h1>{say("done")}</h1><p>{say("close")}</p>'
    else:
        body = f"<p>{say(key)}</p>"
    return _document(request, say("title"), body, status)


def _document(request: Request, title: str, body: str, status: int = 200, referrer: str = "no-referrer") -> HTMLResponse:
    hebrew = _hebrew(request)
    return HTMLResponse(
        f'<!doctype html><html lang="{"he" if hebrew else "en"}" dir="{"rtl" if hebrew else "ltr"}"><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>'
        '<body style="font-family:sans-serif;max-width:32rem;margin:4rem auto;padding:0 1rem;line-height:1.6">'
        f"{body}</body></html>",
        status_code=status,
        headers={"Cache-Control": "no-store", "Referrer-Policy": referrer},
    )


SIGNUP_TEXT = {
    "title": ("Connect your WhatsApp number", "חיבור מספר הוואטסאפ שלכם"),
    "explain": (
        "This connects the WhatsApp Business app number of {name}. The number keeps working on your phone. "
        "You need WhatsApp Business app version 2.24.17 or newer, and the phone in your hand.",
        "החיבור הוא למספר של {name} באפליקציית WhatsApp Business. המספר ממשיך לעבוד בטלפון. "
        "נדרשת אפליקציית WhatsApp Business בגרסה 2.24.17 ומעלה, והטלפון לידכם.",
    ),
    "go": ("Connect WhatsApp", "חיבור וואטסאפ"),
    "working": ("Connecting…", "מתחבר…"),
    "done": ("Connected: ", "מחובר: "),
    "quiet": (
        "Nothing is answered automatically yet. You can close this page.",
        "עדיין לא נשלחות תשובות אוטומטיות. אפשר לסגור את הדף.",
    ),
    "stopped": ("The connection was not finished. Press the button to try again.", "החיבור לא הושלם. לחצו שוב כדי לנסות."),
    "disconnect": ("Disconnect", "ניתוק"),
    "gone": (
        "Disconnected. In the WhatsApp Business app, also open Settings > Account > Business Platform and disconnect there.",
        "נותק. באפליקציית WhatsApp Business פתחו גם הגדרות > חשבון > פלטפורמה עסקית ונתקו גם שם.",
    ),
}

# Meta's Embedded Signup. The code (in the login callback) and the session info (a message event) arrive in either order.
SIGNUP_SCRIPT = r"""
const data = JSON.parse(document.getElementById("signup").textContent);
const go = document.getElementById("go"), status = document.getElementById("status"), off = document.getElementById("off");
let code = "", info = null, ticket = "";
window.fbAsyncInit = () => {
  FB.init({appId: data.app_id, autoLogAppEvents: true, xfbml: true, version: "v27.0"});
  go.disabled = false;
};
window.addEventListener("message", (event) => {
  if (!event.origin.endsWith("facebook.com")) return;
  let message;
  try { message = JSON.parse(event.data); } catch { return; }
  if (message.type !== "WA_EMBEDDED_SIGNUP") return;
  if (String(message.event).startsWith("FINISH")) { info = message; send(); }
  else { status.textContent = (message.data && message.data.error_message) || data.text.stopped; }
});
async function post(path, body) {
  const response = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  const answer = await response.json();
  if (!response.ok) throw new Error(typeof answer.detail === "string" ? answer.detail : data.text.stopped);
  return answer;
}
async function send() {
  if (!code || !info) return;
  const found = info.data || {};
  const body = {link: data.link, code, event: info.event, waba_id: found.waba_id || "", phone_number_id: found.phone_number_id || ""};
  code = ""; info = null;
  go.disabled = true;
  status.textContent = data.text.working;
  try {
    const answer = await post("../../public/whatsapp-signup", body);
    ticket = answer.ticket;
    go.hidden = true;
    off.hidden = false;
    status.textContent = data.text.done + "⁦" + answer.display_number + "⁩. " + data.text.quiet;
  } catch (error) {
    go.disabled = false;
    status.textContent = error.message || data.text.stopped;
  }
}
go.addEventListener("click", () => {
  status.textContent = "";
  code = ""; info = null;
  FB.login((response) => {
    if (response.authResponse) { code = response.authResponse.code; send(); }
    else if (!status.textContent) status.textContent = data.text.stopped;
  }, {
    config_id: data.config_id,
    response_type: "code",
    override_default_response_type: true,
    extras: {setup: {}, featureType: "whatsapp_business_app_onboarding", sessionInfoVersion: "3"},
  });
});
off.addEventListener("click", async () => {
  off.disabled = true;
  try {
    await post("../../public/whatsapp-signup/disconnect", {ticket});
    off.hidden = true;
    status.textContent = data.text.gone;
  } catch (error) {
    off.disabled = false;
    status.textContent = error.message;
  }
});
"""


def _signup_page(request: Request, token: str, name: str) -> HTMLResponse:
    settings = request.app.state.settings
    at = 1 if _hebrew(request) else 0
    text = {key: value[at].format(name=name) for key, value in SIGNUP_TEXT.items()}
    data = {
        "link": token, "text": text,
        "app_id": settings.meta_app_id.strip(), "config_id": settings.meta_wa_signup_config_id.strip(),
    }
    safe = json.dumps(data).replace("<", chr(92) + "u003c")  # cannot close the script element
    body = (
        f'<h1>{escape(text["title"])}</h1><p>{escape(text["explain"])}</p>'
        f'<p><button id="go" disabled>{escape(text["go"])}</button>'
        f'<button id="off" hidden>{escape(text["disconnect"])}</button></p><p id="status" role="status"></p>'
        f'<script type="application/json" id="signup">{safe}</script>'
        f"<script>{SIGNUP_SCRIPT}</script>"
        '<script async defer crossorigin="anonymous" src="https://connect.facebook.net/en_US/sdk.js"></script>'
    )
    # Meta checks which domain the signup was started from, so the origin is sent; the link itself never is.
    return _document(request, escape(text["title"]), body, referrer="origin")


async def _platform_browser(request: Request, session: AsyncSession, company_id: str) -> bool:
    """Signed in here as a platform admin who is not a member of this company."""
    staff = await session_from_token(session, request.cookies.get(SESSION_COOKIE))
    if staff is None or not staff.platform_admin:
        return False
    user = await session.get(User, staff.user_id)
    return not await is_member(session, company_id, user.email if user else None)


def _platform_of(platform: str) -> str:
    if not _known(platform):
        raise HTTPException(status_code=404, detail="Unknown platform.")
    return platform


async def _mcp_server(session: AsyncSession, platform: str, company_id: str) -> McpServer | None:
    server = await session.get(McpServer, platform.removeprefix(MCP))
    return server if server is not None and server.company_id == company_id and server.auth_type == "oauth" else None


@router.get("/connect/{platform}/{token}")
async def open_link(platform: str, token: str, request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    _platform_of(platform)
    found = await read_link(session, request.app.state.settings.api_key, token, platform)
    if found is None:
        return _page(request, "invalid", status=410, platform=platform)
    if await _platform_browser(request, session, found[0]):
        return _page(request, "admin", status=403, platform=platform)
    company = await session.get(Customer, found[0])
    if platform == WHATSAPP:
        if not request.app.state.settings.wa_signup_configured:
            return _page(request, "failed", status=400, platform=platform)
        return _signup_page(request, token, company.name)
    server = await _mcp_server(session, platform, found[0]) if platform.startswith(MCP) else None
    if platform.startswith(MCP) and server is None:
        return _page(request, "invalid", status=410, platform=platform)
    return _page(
        request, "explain", name=company.name, go=f"{token}/go", platform=platform, server=server.name if server else ""
    )


@router.get("/connect/{platform}/{token}/go")
async def start_consent(platform: str, token: str, request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    _platform_of(platform)
    settings = request.app.state.settings
    found = await read_link(session, settings.api_key, token, platform)
    if found is None:
        return _page(request, "invalid", status=410, platform=platform)
    if await _platform_browser(request, session, found[0]):
        return _page(request, "admin", status=403, platform=platform)
    if platform == WHATSAPP:  # its link page starts the signup itself
        return _page(request, "invalid", status=410, platform=platform)
    if platform.startswith(MCP):
        server = await _mcp_server(session, platform, found[0])
        if server is None:
            return _page(request, "invalid", status=410, platform=platform)
        state = sign_state(
            settings.api_key, customer_id=found[0], platform=MCP_STATE,
            sources=[server.id, secrets.token_urlsafe(8)], link=token,
        )
        try:
            await mcp_oauth.prepare(settings, server, session)
        except mcp_oauth.OAuthError as exc:
            server.last_error = str(exc)[:200]
            await session.commit()
            return _page(request, "failed", status=400, platform=platform, server=server.name)
        url = mcp_oauth.authorize_url(settings, server, state)
        await session.commit()
        return RedirectResponse(url, status_code=302)
    if platform == FACEBOOK:
        if not settings.meta_app_configured:
            return _page(request, "failed", status=400, platform=platform)
        return RedirectResponse(facebook_consent_url(settings, found[0], token), status_code=302)
    if platform == SLACK:
        if not settings.slack_configured:
            return _page(request, "failed", status=400, platform=platform)
        base = (settings.public_base_url or "http://127.0.0.1:8000").rstrip("/")
        query = {
            "client_id": settings.slack_client_id.strip(),
            "scope": ",".join(slack.SCOPES),
            "redirect_uri": f"{base}/slack/oauth/callback",
            "state": sign_state(settings.api_key, customer_id=found[0], platform=SLACK, sources=[], link=token),
        }
        return RedirectResponse(f"{slack.AUTHORIZE_URL}?{urlencode(query)}", status_code=302)
    sources = list(PLATFORM_SOURCES[platform])
    state = sign_state(settings.api_key, customer_id=found[0], platform=platform, sources=sources, link=token)
    try:
        url = consent_url(settings, platform, sources, state, choose_account=True)
    except ValueError:
        return _page(request, "failed", status=400, platform=platform)
    return RedirectResponse(url, status_code=302)


@router.get("/mcp-oauth/callback")
async def mcp_callback(
    request: Request,
    session: AsyncSession = Depends(get_session),
    code: str | None = None,
    state: str | None = None,
    iss: str | None = None,
) -> Response:
    """An MCP server's consent screen came back. One redirect URL serves every company and server."""
    settings = request.app.state.settings
    try:
        payload = read_state(settings.api_key, state or "", platform=MCP_STATE)
        server_id = str(payload["sources"][0])
        token = str(payload["link"])
    except (ValueError, KeyError, IndexError):
        return _page(request, "invalid", status=410, platform=MCP)
    platform = MCP + server_id
    found = await read_link(session, settings.api_key, token, platform)
    server = await _mcp_server(session, platform, found[0]) if found else None
    if server is None or found[0] != payload["customer_id"]:
        return _page(request, "invalid", status=410, platform=platform)
    if await _platform_browser(request, session, found[0]):
        return _page(request, "admin", status=403, platform=platform)
    try:
        if not code:
            raise mcp_oauth.OAuthError("The sign-in was not approved.")
        await mcp_oauth.finish(settings, server, state, code, iss)
    except mcp_oauth.OAuthError as exc:
        data = mcp_oauth.load(settings, server)
        if not data.get("tokens"):  # a failed retry leaves a working connection alone
            mcp_oauth.store(settings, server, {**data, "status": "error"})
            server.last_error = str(exc)[:200]
            await session.commit()
        return _page(request, "failed", status=400, platform=platform, server=server.name)
    set_link(await session.get(CustomerConfig, found[0]), keep=False, platform=platform)  # one connection per link
    await session.commit()
    await mcp_client.refresh_tools(settings, server, session)
    server.checked_at = utcnow()
    await session.commit()
    return _page(request, "done", platform=platform, server=server.name)


async def finish_link(
    request: Request, session: AsyncSession, payload: dict, code: str | None
) -> HTMLResponse:
    """The consent screen came back for a customer's link. The connection goes to that company only."""
    settings = request.app.state.settings
    platform = str(payload.get("platform") or "")
    if platform not in PLATFORMS:
        return _page(request, "invalid", status=410)
    found = await read_link(session, settings.api_key, str(payload["link"]), platform)
    if found is None or found[0] != payload["customer_id"]:
        return _page(request, "invalid", status=410, platform=platform)
    if await _platform_browser(request, session, found[0]):
        return _page(request, "admin", status=403, platform=platform)
    if not code:
        return _page(request, "failed", status=400, platform=platform)
    try:
        granted = await exchange_code(settings, platform, code)
    except RuntimeError:
        return _page(request, "failed", status=400, platform=platform)
    email = (granted.account_email or "").strip().lower()
    if not granted.refresh_token or not email:  # an account we cannot name is never attached
        return _page(request, "failed", status=400, platform=platform)
    ours = await session.scalar(
        select(User.id).where(User.role == "platform_admin", func.lower(User.email) == email).limit(1)
    )
    if ours is not None and not await is_member(session, found[0], email):
        return _page(request, "ours", status=403, platform=platform)
    company_id = found[0]
    set_link(await session.get(CustomerConfig, company_id), keep=False, platform=platform)  # one connection per link
    await save_connection(
        session,
        customer_id=company_id,
        platform=platform,
        refresh_token=seal_token(settings, granted.refresh_token),
        scopes=granted.scopes,
        account_email=granted.account_email,
    )
    await enable_customer_sources(session, company_id, list(payload.get("sources") or []))
    return _page(request, "done", platform=platform)
