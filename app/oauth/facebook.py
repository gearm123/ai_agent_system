"""Facebook Login for the platform's Meta app: which Pages a customer lets us answer for."""

from __future__ import annotations

from urllib.parse import urlencode

from app.channels import graph, meta
from app.config import Settings
from app.oauth.flow import callback_url, sign_state

# pages_show_list is what lets us list the customer's Pages to choose from.
SCOPES = ("pages_show_list", "pages_messaging", "pages_manage_metadata", "instagram_basic", "instagram_manage_messages")


def consent_url(settings: Settings, company_id: str, link: str) -> str:
    config_id = settings.meta_login_config_id.strip()
    query = urlencode(
        {
            "client_id": settings.meta_app_id.strip(),
            "redirect_uri": callback_url(settings, "facebook"),
            "response_type": "code",
            **({"config_id": config_id} if config_id else {"scope": ",".join(SCOPES)}),
            "state": sign_state(settings.api_key, customer_id=company_id, platform="facebook", sources=[], link=link),
        }
    )
    return f"https://www.facebook.com/{graph.GRAPH.rsplit('/', 1)[1]}/dialog/oauth?{query}"


async def long_lived_token(settings: Settings, code: str) -> str:
    """The signed-in person's long-lived token. Page tokens read with it do not expire."""
    app = {"client_id": settings.meta_app_id.strip(), "client_secret": settings.meta_app_secret.strip()}
    short = await meta.access_token({**app, "redirect_uri": callback_url(settings, "facebook"), "code": code})
    return await meta.access_token({**app, "grant_type": "fb_exchange_token", "fb_exchange_token": short})
