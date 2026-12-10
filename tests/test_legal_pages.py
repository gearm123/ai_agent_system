"""The public privacy, terms and data deletion pages."""

from __future__ import annotations

import pytest

PAGES = {
    "/privacy": ("Privacy policy", "מדיניות פרטיות"),
    "/terms": ("Customer data terms", "תנאי מידע ללקוחות"),
    "/data-deletion": ("Data deletion instructions", "הוראות למחיקת מידע"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PAGES)
async def test_public_in_both_languages_and_cacheable(api, path):
    client, _ = api
    for lang, direction, heading in (("en", "ltr", PAGES[path][0]), ("he", "rtl", PAGES[path][1])):
        response = await client.get(f"{path}?lang={lang}")
        assert response.status_code == 200
        assert f'<html lang="{lang}" dir="{direction}">' in response.text
        assert f"<h1>{heading}</h1>" in response.text
        assert "2026-" in response.text
        assert "DRAFT" not in response.text and "טיוטה" not in response.text
        assert response.headers["cache-control"] == "public, max-age=3600"
        assert response.headers["vary"] == "Accept-Language"
        assert "set-cookie" not in response.headers
        assert (await client.head(f"{path}?lang={lang}")).status_code == 200


@pytest.mark.asyncio
async def test_language_follows_the_browser_and_the_link_wins(api):
    client, _ = api
    hebrew = {"Accept-Language": "he-IL,he;q=0.9,en;q=0.8"}
    assert 'lang="he"' in (await client.get("/privacy", headers=hebrew)).text
    assert 'lang="en" dir' in (await client.get("/privacy?lang=en", headers=hebrew)).text
    assert 'lang="en" dir' in (await client.get("/privacy")).text


@pytest.mark.asyncio
async def test_contact_address_comes_from_the_settings(api):
    client, application = api
    assert "[TO FILL: privacy contact email]" in (await client.get("/data-deletion")).text
    application.state.settings = application.state.settings.model_copy(
        update={"privacy_contact_email": "privacy@platform.test"}
    )
    page = (await client.get("/data-deletion")).text
    assert "privacy@platform.test" in page and "privacy contact email" not in page
