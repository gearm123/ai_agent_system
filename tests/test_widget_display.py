"""The public widget config carries the display settings, with defaults for a widget that sets none."""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_widget_config_returns_display_defaults(api):
    client, _application = api
    admin = {"X-API-Key": "test-key"}
    await client.put("/customers/plant", headers=admin, json={"name": "Plant", "agents": ["office-assistant"]})
    created = await client.post("/widgets", headers=admin, json={"company_id": "plant", "agent_name": "office-assistant"})
    assert created.status_code == 200
    config = await client.get(f"/public/widgets/{created.json()['public_key']}/config")
    body = config.json()
    assert body["display_mode"] == "bubble"
    assert body["auto_open"] is False
    assert body["auto_open_delay"] == 5
    assert body["teaser_text"] == ""
    assert body["launcher_label"] == ""

    invalid = await client.post(
        "/widgets",
        headers=admin,
        json={"company_id": "plant", "agent_name": "office-assistant", "display_mode": "popup"},
    )
    assert invalid.status_code == 422
