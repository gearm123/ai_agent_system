"""The public widget config says whether customers can sign in. It is off unless the company turns it on."""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_widget_config_has_customer_signin_off_by_default(api):
    client, _application = api
    admin = {"X-API-Key": "test-key"}
    await client.put("/customers/plant", headers=admin, json={"name": "Plant", "agents": ["office-assistant"]})
    created = await client.post(
        "/widgets",
        headers=admin,
        json={"company_id": "plant", "agent_name": "office-assistant"},
    )
    assert created.status_code == 200
    assert created.json()["customer_signin"] is False
    config = await client.get(f"/public/widgets/{created.json()['public_key']}/config")
    assert config.status_code == 200
    assert config.json()["customer_signin"] is False
