"""Read-only SQL database connections, next to REST and GraphQL. A temporary SQLite file stands in for the server."""

from __future__ import annotations

import asyncio
import datetime
import decimal
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine

from app.connectors import sql_db
from app.db.models import Approval, ChangeRecord
from tests.test_api_connections import _add, _chat, _configured, systems  # noqa: F401
from tests.test_graphql_connections import _seen

PASSWORD = "hunter2-secret"
URL = f"postgresql://reader:{PASSWORD}@db.internal:5432/shop"
TOOL = "api_shop_request"


@pytest.fixture
def database(tmp_path, monkeypatch) -> dict:
    """A SQLite file with orders and users, in place of the server. Records how it was opened."""
    path = tmp_path / "shop.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE orders (id INTEGER, total TEXT)")
        db.execute("CREATE TABLE users (id INTEGER, email TEXT)")
        db.executemany("INSERT INTO orders VALUES (?, ?)", [(n, f"{n}.50") for n in range(1, 6)])
        db.execute("INSERT INTO users VALUES (1, 'a@b.c')")
    seen: dict = {"opened": [], "started": []}

    def make_engine(url: str):
        seen["opened"].append(url)
        return create_async_engine(f"sqlite+aiosqlite:///{path.as_posix()}")

    async def start(conn, dialect: str) -> None:  # the server-specific read-only commands are checked on a real server
        seen["started"].append(dialect)
        await conn.exec_driver_sql("BEGIN")

    monkeypatch.setattr(sql_db, "make_engine", make_engine)
    monkeypatch.setattr(sql_db, "_start_read_only", start)
    return seen


async def _sql(client, headers, **extra) -> dict:
    done = await client.post("/staff/company-api/connections", headers=headers, json={
        "name": "Shop", "base_url": "sql", "token": URL, "guide": "orders(id, total).", "kind": "sql",
        "query_fields": ["orders", "public.items"], "row_limit": 3, **extra,
    })
    assert done.status_code == 200, done.text
    return done.json()


@pytest.mark.asyncio
async def test_an_allowed_select_runs_with_the_row_limit(api, systems, database):
    client, application = api
    headers = await _configured(application)
    saved = await _sql(client, headers)
    shown = saved["company_api_connections"][0]
    assert (shown["kind"], shown["token_set"], shown["row_limit"], shown["query_fields"]) == ("sql", True, 3, ["orders", "public.items"])
    assert PASSWORD not in str(saved) and "db.internal" not in str(saved)
    _, gemini = await _chat(client, application, headers, (TOOL, {"sql": "SELECT id, total FROM orders ORDER BY id"}))
    seen = _seen(gemini)
    assert '"truncated": true' in seen and '"row_count": 3' in seen and "PARTIAL" in seen and "orders(id, total)." in seen
    assert database["started"] == ["postgres"] and database["opened"][0].startswith("postgresql+psycopg://")
    async with application.state.session_factory() as session:  # no write path: no approval, no change record
        assert (await session.execute(select(Approval))).first() is None
        assert (await session.execute(select(ChangeRecord))).first() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("sql", [
    "INSERT INTO orders VALUES (9, '1')", "UPDATE orders SET total = '0'", "DELETE FROM orders", "DROP TABLE orders",
    "SELECT 1; SELECT 2", "SELECT * FROM orders; DROP TABLE orders",
    "SELECT * FROM users",
    "SELECT * FROM orders WHERE id IN (SELECT id FROM users)",
    "WITH c AS (SELECT * FROM users) SELECT * FROM c",
    "SELECT * FROM pg_catalog.pg_user", "SELECT * FROM information_schema.tables",
    "SELECT * INTO copy FROM orders", "SELECT * FROM orders FOR UPDATE",
])
async def test_anything_but_one_allowed_select_is_refused(api, systems, database, sql):
    client, application = api
    headers = await _configured(application)
    await _sql(client, headers)
    _, gemini = await _chat(client, application, headers, (TOOL, {"sql": sql}))
    assert database["opened"] == []  # never reached the database
    assert '"error"' in _seen(gemini)


def test_the_checks_directly():
    tables = ["orders"]
    sql_db.check("WITH c AS (SELECT * FROM orders) SELECT * FROM c", tables, "postgres")
    sql_db.check("SELECT o.id FROM orders o JOIN orders p ON p.id = o.id", tables, "mysql")
    for refused in ("SELECT * FROM mysql.user", "SELECT * FROM performance_schema.threads", "SELECT * FROM orders INTO OUTFILE '/x'",
                    "SELECT pg_read_file('/etc/passwd')", "SELECT * FROM orders LOCK IN SHARE MODE", "SELECT * FROM public.orders"):
        with pytest.raises(sql_db.Refused):
            sql_db.check(refused, tables, "mysql" if "mysql" in refused or "INTO" in refused or "LOCK" in refused else "postgres")


def test_only_postgresql_and_mysql_urls_and_json_safe_values():
    assert sql_db.parse_url("mysql://u:p@h/db")[1].startswith("mysql+aiomysql://")
    assert sql_db.parse_url("postgres://u:p@h/db")[1].startswith("postgresql+psycopg://")
    for url in ("sqlite:///x.db", "mssql://u:p@h/db", "not a url"):
        with pytest.raises(sql_db.Refused):
            sql_db.parse_url(url)
    assert sql_db._plain(decimal.Decimal("1.50")) == "1.50"
    assert sql_db._plain(datetime.date(2026, 1, 2)) == "2026-01-02"
    assert sql_db._plain(datetime.datetime(2026, 1, 2, 3, 4)) == "2026-01-02 03:04:00"


@pytest.mark.asyncio
async def test_a_timeout_and_a_database_error_leak_no_secret(api, systems, database, monkeypatch):
    client, application = api
    headers = await _configured(application)
    await _sql(client, headers)
    monkeypatch.setattr(sql_db, "TIMEOUT_SECONDS", 0.05)

    async def slow(*args, **kwargs):
        await asyncio.sleep(5)

    monkeypatch.setattr(sql_db, "_fetch", slow)
    _, gemini = await _chat(client, application, headers, (TOOL, {"sql": "SELECT * FROM orders"}))
    assert "was stopped" in _seen(gemini) and PASSWORD not in _seen(gemini)

    def broken(url):
        raise OperationalError("connect", {}, Exception(f'could not connect to server at "db.internal" as reader with {PASSWORD}: {url}'))

    monkeypatch.setattr(sql_db, "make_engine", broken)
    _, gemini = await _chat(client, application, headers, (TOOL, {"sql": "SELECT * FROM orders"}))
    seen = _seen(gemini)
    assert "Database error (OperationalError)" in seen
    assert PASSWORD not in seen and "db.internal" not in seen and "reader" not in seen.split("Database error")[1]


@pytest.mark.asyncio
async def test_the_setup_checks_the_url_and_tables_and_keeps_the_secret(api, systems, database):
    client, application = api
    headers = await _configured(application)
    base = {"name": "Shop", "base_url": "sql", "kind": "sql", "query_fields": ["orders"]}
    for extra in ({"token": "sqlite:///x.db"}, {"token": ""}, {"token": URL, "query_fields": []}, {"token": URL, "query_fields": ["a; drop"]}, {"token": URL, "row_limit": 5000}):
        done = await client.post("/staff/company-api/connections", headers=headers, json={**base, **extra})
        assert done.status_code in (400, 422), extra
    saved = await _sql(client, headers)
    one = saved["company_api_connections"][0]
    tried = await client.post("/staff/company-api/test", headers=headers, json={"connection": one["id"], "query": "SELECT id FROM orders"})
    assert tried.json()["ok"] is True
    refused = await client.post("/staff/company-api/test", headers=headers, json={"connection": one["id"], "query": "SELECT * FROM users"})
    assert refused.json()["ok"] is False
    edited = await client.put(f"/staff/company-api/connections/{one['id']}", headers=headers, json={**base, "token": "", "row_limit": 10})
    assert edited.status_code == 200 and edited.json()["company_api_connections"][0]["row_limit"] == 10
    assert (await client.get("/staff/settings", headers=headers)).text.count(PASSWORD) == 0
    async with application.state.session_factory() as session:
        from app.companies import load_company

        company = await load_company(session, application.state.settings, "acme_test")
    assert company.company_api_connections[0].token == URL  # kept, and stored encrypted


@pytest.mark.asyncio
async def test_rest_connections_are_unchanged(api, systems):
    client, application = api
    headers = await _configured(application)
    saved = await _add(client, headers, "HubSpot")
    one = saved["company_api_connections"][0]
    assert (one["kind"], one["row_limit"], one["base_url"]) == ("rest", 200, "https://hubspot.test")


def test_the_migration_keeps_existing_rows_as_they_were(tmp_path):
    root = Path(__file__).resolve().parents[1]
    database = tmp_path / "sql.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{database.as_posix()}"}

    def alembic(*args):
        done = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=root, env=env, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr[-2000:]

    alembic("upgrade", "061_graphql_connections")
    with sqlite3.connect(database) as db:
        db.execute("INSERT INTO customers (id, name, created_at) VALUES ('one', 'one', '2026-01-01')")
        db.execute(
            "INSERT INTO company_api_connections (id, customer_id, slug, name, base_url, auth, token_enc, guide, template, removed, created_at)"
            " VALUES ('c1', 'one', 'crm', 'CRM', 'https://crm.test', 'bearer', '', '', '', 0, '2026-01-01')"
        )
    alembic("upgrade", "head")
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT kind, base_url, row_limit FROM company_api_connections").fetchall() == [("rest", "https://crm.test", 200)]
