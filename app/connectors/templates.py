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

def _pipedrive_create(root: str) -> dict:
    return {"method": "POST", "path": root, "delete": f"{root}/{{id}}"}


def _pipedrive_update(root: str) -> dict:
    return {"method": "PATCH", "path": f"{root}/{{id}}", "read": f"{root}/{{id}}", "read_root": "data"}


PIPEDRIVE_GUIDE = """Pipedrive CRM. Records are persons, organizations, deals, activities and notes. Every id is a number, such as 512; never use a name or an email as an id.
A response looks like {"success": true, "data": ...}. A list also gives additional_data.next_cursor (notes: additional_data.pagination); pass it back to get more.

Persons, organizations and deals:
- List: GET /api/v2/persons with params {"limit": 20}
- Search: GET /api/v2/persons/search with params {"term": "noa", "limit": 10}. A term needs at least 2 characters.
- Read: GET /api/v2/persons/{id}
Organizations and deals use the same calls under /api/v2/organizations and /api/v2/deals.

Activities and notes have no search. List them with a filter and read what comes back:
- GET /api/v2/activities with params such as {"deal_id": 5} or {"person_id": 512}; GET /api/v2/activities/{id}
- GET /api/v1/notes with params such as {"deal_id": 5}, {"person_id": 512} or {"org_id": 3}; GET /api/v1/notes/{id}

Writes:
- Create a person: POST /api/v2/persons with body {"name": "...", "emails": [{"value": "a@example.com", "primary": true}], "phones": [{"value": "...", "primary": true}], "org_id": 3}
- Update a person: PATCH /api/v2/persons/{id} with only the fields you are changing
- Create a deal: POST /api/v2/deals with body {"title": "...", "value": 1000, "currency": "USD", "person_id": 512, "org_id": 3}
- Update a deal: PATCH /api/v2/deals/{id}, such as {"stage_id": 4} or {"status": "won"}
- Add a note: POST /api/v1/notes with body {"content": "...", "deal_id": 5} (or person_id or org_id)
- Add an activity: POST /api/v2/activities with body {"subject": "...", "type": "call", "due_date": "2026-01-31", "due_time": "10:00", "deal_id": 5, "participants": [{"person_id": 512, "primary": true}]}

Find the id with a search before reading or updating."""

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
    {
        "key": "pipedrive",
        "name": "Pipedrive (API token)",
        "base_url": "https://api.pipedrive.com",
        "auth": "header:x-api-token",
        "guide": PIPEDRIVE_GUIDE,
        # Notes exist only in version 1 of the API.
        "allowed_paths": [
            "/api/v2/persons", "/api/v2/organizations", "/api/v2/deals", "/api/v2/activities", "/api/v1/notes",
        ],
        "write_paths": [
            _pipedrive_create("/api/v2/persons"),
            _pipedrive_update("/api/v2/persons"),
            _pipedrive_create("/api/v2/deals"),
            _pipedrive_update("/api/v2/deals"),
            _pipedrive_create("/api/v1/notes"),
            _pipedrive_create("/api/v2/activities"),
        ],
        "write_policy": {
            "default": "auto",
            "approve_deletes": True,
            "approve_bulk_over": 10,
            "rules": [{"match": {"tool": "company_api_request", "method": "DELETE"}, "decision": "approve"}],
        },
    },
]


# Lead push mappings, used when the chosen connection was made from this template and the Leads section has no
# mapping of its own. Placeholders: {name} {email} {phone} {interest} {summary}. A value left empty is dropped.
LEAD_PRESETS: dict[str, dict] = {
    "hubspot": {
        "method": "POST",
        "path": "/crm/v3/objects/contacts",
        "body": '{"properties": {"firstname": "{name}", "email": "{email}", "phone": "{phone}", "message": "{interest}: {summary}"}}',
    },
    "pipedrive": {
        "method": "POST",
        "path": "/api/v2/persons",
        "body": '{"name": "{name}", "emails": [{"value": "{email}", "primary": true}], "phones": [{"value": "{phone}", "primary": true}]}',
    },
}
