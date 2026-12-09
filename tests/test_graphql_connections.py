"""GraphQL Company API connections, next to the REST ones."""

from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import select

from app.connectors.graphql import Refused, analyze
from app.core.approvals import execute_approval
from app.db.models import Approval, ChangeRecord
from tests.test_api_connections import FIRST, _add, _chat, _configured, systems  # noqa: F401
from tests.test_change_decisions import _decide
from tests.test_write_policy import UPDATE

ENDPOINT = "https://crm.test/graphql"
TOOL = "api_crm_request"
READ = "query Deals { deals { id title } }"
WRITE = 'mutation { closeDeal(id: 5) { id status } }'


async def _graphql(client, headers) -> dict:
    done = await client.post("/staff/company-api/connections", headers=headers, json={
        "name": "CRM", "base_url": ENDPOINT, "token": "secret", "guide": "Deals live here.", "kind": "graphql",
        "query_fields": ["deals"], "mutation_fields": ["closeDeal"],
    })
    assert done.status_code == 200, done.text
    return done.json()


def _seen(gemini) -> str:
    """What the agent was shown: the instructions of the first call and everything after the tool ran."""
    answers = [
        json.dumps(part.function_response.response, default=str)
        for content in gemini.calls[-1]["contents"] for part in content.parts or [] if part.function_response
    ]
    return str(gemini.calls[0]["system_instruction"]) + " ".join(answers)


def _route(respx_mock, payload: dict):
    return respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=payload))


def test_root_fields_are_found_through_fragments_and_inline_fragments():
    found = analyze("query { ...Parts } fragment Parts on Query { deals { id } ... on Query { users { id } } }")
    assert (found.kind, found.fields) == ("query", ["deals", "users"])
    assert analyze(WRITE).kind == "mutation"


@pytest.mark.parametrize("query", ["subscription { dealAdded { id } }", "query A { deals { id } } query B { users { id } }", "{ deals", "query { ...Gone }", ""])
def test_unsupported_operations_are_refused(query):
    with pytest.raises(Refused):
        analyze(query)


@pytest.mark.asyncio
async def test_an_allowed_query_runs_at_once(api, systems, respx_mock):
    client, application = api
    headers = await _configured(application)
    saved = await _graphql(client, headers)
    assert saved["company_api_connections"][0]["kind"] == "graphql" and saved["company_api_base_url"] == FIRST
    route = _route(respx_mock, {"data": {"deals": [{"id": "1", "title": "Big"}]}})
    _, gemini = await _chat(client, application, headers, (TOOL, {"query": READ, "variables": {"first": 3}}))
    sent = json.loads(route.calls.last.request.content)
    assert sent == {"query": READ, "variables": {"first": 3}}
    assert route.calls.last.request.headers["authorization"] == "Bearer secret"
    assert "Big" in _seen(gemini) and "Deals live here." in _seen(gemini)
    async with application.state.session_factory() as session:
        assert (await session.execute(select(Approval))).first() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("query", [
    "query { users { id } }",
    "query { ...Sneaky } fragment Sneaky on Query { users { id } }",
    "query { deals { id } ... on Query { users { id } } }",
    "subscription { deals { id } }",
])
async def test_other_root_fields_and_subscriptions_are_refused(api, systems, respx_mock, query):
    client, application = api
    headers = await _configured(application)
    await _graphql(client, headers)
    route = _route(respx_mock, {"data": {}})
    _, gemini = await _chat(client, application, headers, (TOOL, {"query": query}))
    assert not route.called
    assert ("not allowed on this API connection" in _seen(gemini)) or ("Subscriptions are not supported" in _seen(gemini))


@pytest.mark.asyncio
async def test_a_mutation_waits_for_approval_and_runs_on_approve(api, systems, respx_mock):
    client, application = api
    headers = await _configured(application)  # the company's default is execute-then-review
    await _graphql(client, headers)
    route = _route(respx_mock, {"data": {"closeDeal": {"id": "5", "status": "won"}}})
    message, _ = await _chat(client, application, headers, (TOOL, {"query": WRITE, "summary": "Close deal 5"}))
    assert message is None and not route.called
    async with application.state.session_factory() as session:
        approval = (await session.execute(select(Approval))).scalar_one()
        assert approval.action == TOOL and approval.status == "pending" and approval.summary == "Close deal 5"
        done = await execute_approval(
            session, approval, decided_by="dana", registry=application.state.registry,
            settings=application.state.settings, gemini=None, agents=application.state.agents,
        )
        assert done.status == "executed", done.result
        change = (await session.execute(select(ChangeRecord))).scalar_one()
    assert route.call_count == 1 and json.loads(route.calls.last.request.content)["query"] == WRITE
    assert (change.tool, change.method, change.path, change.reversible) == (TOOL, "MUTATION", "closeDeal", False)


@pytest.mark.asyncio
async def test_a_mutation_that_is_not_allow_listed_is_not_even_queued(api, systems, respx_mock):
    client, application = api
    headers = await _configured(application)
    await _graphql(client, headers)
    route = _route(respx_mock, {"data": {}})
    await _chat(client, application, headers, (TOOL, {"query": "mutation { deleteAll { ok } }"}))
    assert not route.called
    async with application.state.session_factory() as session:
        assert (await session.execute(select(Approval))).first() is None


@pytest.mark.asyncio
async def test_a_graphql_error_comes_back_as_an_error(api, systems, respx_mock):
    client, application = api
    headers = await _configured(application)
    await _graphql(client, headers)
    _route(respx_mock, {"data": None, "errors": [{"message": "Deal store is down"}]})
    _, gemini = await _chat(client, application, headers, (TOOL, {"query": READ}))
    assert "GraphQL error: Deal store is down" in _seen(gemini)


@pytest.mark.asyncio
async def test_a_rest_connection_is_unchanged(api, systems):
    client, application = api
    headers = await _configured(application)
    saved = await _add(client, headers, "HubSpot")
    assert saved["company_api_connections"][0]["kind"] == "rest"
    assert saved["company_api_connections"][0]["write_paths"] and saved["company_api_connections"][0]["query_fields"] == []
    message, _ = await _chat(client, application, headers, ("api_hubspot_request", UPDATE))
    assert message["content"]["items"][0]["summary"] == "HubSpot · lead 212: status new → contacted"
    assert systems["https://hubspot.test"].writes == [("PATCH", "/leads/212")]
    assert (await _decide(client, headers, message, "reject")).status_code == 200
    assert systems["https://hubspot.test"].lead["status"] == "new"


def test_the_migration_keeps_existing_connections_rest(tmp_path):
    import os
    import sqlite3
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    database = tmp_path / "graphql.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{database.as_posix()}"}

    def alembic(*args):
        done = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=root, env=env, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr[-2000:]

    alembic("upgrade", "060_api_connections")
    with sqlite3.connect(database) as db:
        db.execute("INSERT INTO customers (id, name, created_at) VALUES ('one', 'one', '2026-01-01')")
        db.execute(
            "INSERT INTO company_api_connections (id, customer_id, slug, name, base_url, auth, token_enc, guide, template, removed, created_at)"
            " VALUES ('c1', 'one', 'crm', 'CRM', 'https://crm.test', 'bearer', '', '', '', 0, '2026-01-01')"
        )
    alembic("upgrade", "head")
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT kind, query_fields, mutation_fields FROM company_api_connections").fetchall() == [("rest", None, None)]
