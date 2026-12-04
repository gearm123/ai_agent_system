"""API import: a small OpenAPI document, the setup helper's answers, and that nothing is saved."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import update

from app.db.models import StaffSession, User
from tests.test_change_decisions import _staff

RECORD = {"type": "object", "properties": {"name": {"type": "string"}, "phone": {"type": "string"}}}
WRAPPED = {"type": "object", "properties": {"data": {"$ref": "#/components/schemas/Lead"}}}


def _op(tag: str, body: dict | None = None, reply: dict | None = None) -> dict:
    op: dict = {"tags": [tag], "responses": {"200": {"content": {"application/json": {"schema": reply or {}}}}}}
    if body:
        op["requestBody"] = {"content": {"application/json": {"schema": body}}}
    return op


SPEC = {
    "openapi": "3.0.0",
    "info": {"title": "Leads"},
    "servers": [{"url": "https://api.example.com/v1"}],
    "security": [{"key": []}],
    "components": {
        "securitySchemes": {"key": {"type": "apiKey", "in": "header", "name": "X-Api-Key"}},
        "schemas": {"Lead": RECORD},
    },
    "paths": {
        "/leads": {"get": _op("leads"), "post": _op("leads", WRAPPED)},
        "/leads/search": {"post": _op("leads", RECORD)},
        "/leads/{lead-id}": {
            "get": _op("leads", reply=WRAPPED), "patch": _op("leads", WRAPPED), "delete": _op("leads"),
        },
        "/notes": {"post": _op("notes", RECORD)},
        "/admin/users": {"get": _op("admin")},
    },
}


async def _promote(application) -> None:
    async with application.state.session_factory() as session:
        await session.execute(update(StaffSession).values(platform_admin=True))
        await session.execute(update(User).where(User.id == "dana").values(role="platform_admin"))
        await session.commit()


async def _headers(application) -> dict:
    headers = await _staff(application)
    await _promote(application)
    return headers


async def _import(client, headers, **body):
    return await client.post("/staff/company-api/import", headers=headers, json=body)


@pytest.mark.asyncio
async def test_openapi_gives_paths_and_mappings_and_saves_nothing(api):
    client, application = api
    headers = await _headers(application)
    before = (await client.get("/staff/settings", headers=headers)).json()
    listed = (await _import(client, headers, text=json.dumps(SPEC))).json()
    assert listed["proposal"] is None and {row["tag"] for row in listed["endpoints"]} == {"leads", "notes", "admin"}
    done = (await _import(client, headers, text=json.dumps(SPEC), tags=["leads"], paths=["/notes"])).json()
    proposal = done["proposal"]
    assert done["kind"] == "openapi"
    assert proposal["base_url"] == "https://api.example.com/v1" and proposal["auth"] == "header:X-Api-Key"
    assert proposal["allowed_paths"] == ["/leads", "/notes"]
    assert sorted(proposal["write_paths"], key=lambda rule: (rule["path"], rule["method"])) == [
        {"method": "POST", "path": "/leads", "delete": "/leads/{id}", "body_root": "data"},
        {"method": "POST", "path": "/leads/search", "read_only": True},
        {"method": "PATCH", "path": "/leads/{lead_id}", "read": "/leads/{lead_id}", "body_root": "data"},
    ]
    assert "PATCH /leads/{lead_id}" in proposal["guide"] and "data: {name: string" in proposal["guide"]
    assert "/admin/users" not in proposal["guide"] and any("/notes" in item for item in done["warnings"])
    assert (await client.get("/staff/settings", headers=headers)).json() == before


class Helper:
    def __init__(self, answer: dict) -> None:
        self.answer = answer

    async def structured_extract(self, **_kwargs):
        return self.answer


GOOD = {
    "base_url": "https://crm.example.com", "auth": "bearer", "guide": "Send Authorization: Bearer abcdefgh12345678XYZ",
    "allowed_paths": ["/contacts"], "write_paths": [{"method": "PATCH", "path": "/contacts/{id}", "read": "/contacts/{id}"}],
    "token": "never-kept",
}


@pytest.mark.asyncio
async def test_plain_docs_go_to_the_helper(api):
    client, application = api
    headers = await _headers(application)
    before = (await client.get("/staff/settings", headers=headers)).json()
    application.state.gemini = Helper(GOOD)
    done = (await _import(client, headers, text="Our CRM: GET /contacts lists contacts.")).json()
    assert done["kind"] == "ai" and "AI-proposed" in done["warnings"][0]
    assert done["proposal"]["write_paths"] == GOOD["write_paths"]
    assert "never-kept" not in json.dumps(done) and "abcdefgh12345678XYZ" not in done["proposal"]["guide"]
    assert (await client.get("/staff/settings", headers=headers)).json() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"auth": "token abc"},
    {"allowed_paths": ["/"]},
    {"write_paths": [{"method": "DELETE", "path": "/contacts/{id}"}]},
    {"guide": None},
])
async def test_invalid_helper_output_is_rejected(api, change):
    client, application = api
    headers = await _headers(application)
    application.state.gemini = Helper({**GOOD, **change})
    refused = await _import(client, headers, text="Some docs")
    assert refused.status_code == 422, refused.text


@pytest.mark.asyncio
async def test_only_a_platform_admin_imports_and_private_urls_are_refused(api):
    client, application = api
    headers = await _staff(application)
    assert (await _import(client, headers, text=json.dumps(SPEC))).status_code == 403
    await _promote(application)
    assert (await _import(client, headers, url="http://127.0.0.1/openapi.json")).status_code == 422
