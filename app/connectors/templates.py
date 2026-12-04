"""Ready-made company API settings. A template only fills the form: the admin adds the secret and saves."""

from __future__ import annotations


def _hubspot_paths(kind: str) -> list[dict]:
    root = f"/crm/v3/objects/{kind}"
    return [
        {"method": "POST", "path": f"{root}/search", "read_only": True},
        {"method": "PATCH", "path": f"{root}/{{id}}", "read": f"{root}/{{id}}?properties={{fields}}", "body_root": "properties"},
        {"method": "POST", "path": root, "delete": f"{root}/{{id}}", "body_root": "properties"},
    ]


HUBSPOT_GUIDE = """HubSpot CRM. Records are contacts and deals. Every id is a number, such as 512; never use a name or an email as an id.
A record looks like {"id": "512", "properties": {...}}.

Contacts:
- List: GET /crm/v3/objects/contacts with params {"limit": 20, "properties": "firstname,lastname,email,phone"}
- Search: POST /crm/v3/objects/contacts/search
- Read: GET /crm/v3/objects/contacts/{id} with params {"properties": "firstname,lastname,email,phone"}
- Create: POST /crm/v3/objects/contacts with body {"properties": {"email": "...", "firstname": "...", "lastname": "..."}}
- Update: PATCH /crm/v3/objects/contacts/{id} with body {"properties": {"phone": "..."}}

Deals use the same calls under /crm/v3/objects/deals. Common deal properties: dealname, amount, dealstage, pipeline, closedate.

Search body:
{"filterGroups": [{"filters": [{"propertyName": "email", "operator": "EQ", "value": "a@example.com"}]}], "properties": ["firstname", "lastname", "email"], "limit": 10}
Operators include EQ, NEQ, GT, LT, CONTAINS_TOKEN and HAS_PROPERTY. For free text send {"query": "text", "limit": 10}.

Send only the properties you are changing. Find the id with a search before reading or updating."""

TEMPLATES: list[dict] = [
    {
        "key": "hubspot",
        "name": "HubSpot (private app token)",
        "base_url": "https://api.hubapi.com",
        "auth": "bearer",
        "guide": HUBSPOT_GUIDE,
        "allowed_paths": ["/crm/v3/objects/contacts", "/crm/v3/objects/deals"],
        "write_paths": [*_hubspot_paths("contacts"), *_hubspot_paths("deals")],
        # Mapped creates and updates run and can be reverted. Deletes, and any unmapped write, wait for a person.
        "write_policy": {
            "default": "auto",
            "approve_deletes": True,
            "approve_bulk_over": 10,
            "rules": [{"match": {"tool": "company_api_request", "method": "DELETE"}, "decision": "approve"}],
        },
    },
]
