"""SQL database connections (PostgreSQL and MySQL), read-only: one checked SELECT per call."""

from __future__ import annotations

import asyncio
import datetime
import decimal
import re
import uuid
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool
from sqlglot import exp

from app.connectors.api_connections import ApiConnection

DEFAULT_ROW_LIMIT = 200
MAX_ROW_LIMIT = 1000
TIMEOUT_SECONDS = 10.0
SYSTEM_SCHEMAS = {"pg_catalog", "information_schema", "mysql", "performance_schema", "sys", "pg_toast"}
_NAME = re.compile(r"[A-Za-z_][\w$]*(\.[A-Za-z_][\w$]*)?")
_DIALECTS = {"postgresql": "postgres", "postgres": "postgres", "mysql": "mysql", "mariadb": "mysql"}
_DRIVERS = {"postgres": "postgresql+psycopg", "mysql": "mysql+aiomysql"}
# Functions that read files, reach other servers, run text as SQL, or change settings.
_FORBIDDEN_FUNCTIONS = (
    "pg_", "lo_", "dblink", "query_to_xml", "table_to_xml", "cursor_to_xml", "database_to_xml", "schema_to_xml",
    "set_config", "load_file", "sys_exec", "sys_eval", "benchmark", "sleep", "get_lock", "xmlparse",
)
_WRITING = (
    exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create, exp.Drop, exp.Alter, exp.Command, exp.Into,
    exp.Lock, exp.Set, exp.Copy, exp.TruncateTable, exp.Use, exp.Transaction, exp.Commit, exp.Rollback,
)


class Refused(ValueError):
    """The query must not run. The message goes back to the agent."""


def parse_url(raw: str) -> tuple[str, str]:
    """The sqlglot dialect and the async driver URL. Raises Refused for anything but PostgreSQL and MySQL."""
    try:
        url = make_url((raw or "").strip())
    except Exception as exc:
        raise Refused("The connection URL is not valid.") from exc
    dialect = _DIALECTS.get(url.get_backend_name())
    if dialect is None:
        raise Refused("Only PostgreSQL (postgresql://...) and MySQL (mysql://...) are supported.")
    return dialect, url.set(drivername=_DRIVERS[dialect]).render_as_string(hide_password=False)


def normalize_tables(names: list[str]) -> list[str]:
    return [item.strip().lower() for item in names if item.strip()]


def valid_table(name: str) -> bool:
    return bool(_NAME.fullmatch(name.strip()))


def check(sql: Any, tables: list[str], dialect: str) -> exp.Expression:
    """The parsed query, if it is one SELECT over allow-listed tables only. Otherwise Refused."""
    if not isinstance(sql, str) or not sql.strip():
        raise Refused("Give a SELECT query.")
    try:
        statements = [item for item in sqlglot.parse(sql, read=dialect) if item is not None]
    except sqlglot.errors.SqlglotError as exc:
        raise Refused("The SQL could not be read. Send one valid SELECT query.") from exc
    if len(statements) != 1:
        raise Refused("Send exactly one SELECT statement.")
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.SetOperation)):
        raise Refused("Only SELECT queries are allowed.")
    allowed = set(normalize_tables(tables))
    ctes = {item.alias_or_name.lower() for item in tree.find_all(exp.CTE)}
    for node in tree.walk():
        if isinstance(node, _WRITING):
            raise Refused("Only plain SELECT queries are allowed: no writes, locks or SELECT INTO.")
        if isinstance(node, exp.Func):
            name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
            if name.startswith(_FORBIDDEN_FUNCTIONS):
                raise Refused(f"The function {name} is not allowed.")
        if isinstance(node, exp.Table):
            if not isinstance(node.this, exp.Identifier):
                raise Refused("Only plain tables and views can be queried.")
            name, schema = node.name.lower(), node.db.lower()
            if schema in SYSTEM_SCHEMAS or node.catalog.lower() in SYSTEM_SCHEMAS:
                raise Refused("System schemas cannot be queried.")
            if node.catalog:
                raise Refused("Name tables as table or schema.table.")
            if not schema and name in ctes:
                continue
            full = f"{schema}.{name}" if schema else name
            if full not in allowed:
                raise Refused(f"The table {full} is not allowed on this connection. Allowed: {', '.join(sorted(allowed)) or 'none'}.")
    return tree


def refusal_for(connection: ApiConnection, sql: Any) -> str | None:
    try:
        check(sql, connection.query_fields, parse_url(connection.token)[0] if connection.token else "postgres")
    except Refused as exc:
        return str(exc)
    return None


def make_engine(url: str) -> AsyncEngine:
    return create_async_engine(url, poolclass=NullPool, connect_args={"connect_timeout": 10} if "mysql" in url else {"connect_timeout": 10})


async def _start_read_only(conn: Any, dialect: str) -> None:
    """Inside an autocommit connection: open a read-only transaction with the statement timeout."""
    if dialect == "mysql":
        await conn.exec_driver_sql(f"SET SESSION MAX_EXECUTION_TIME={int(TIMEOUT_SECONDS * 1000)}")
        await conn.exec_driver_sql("START TRANSACTION READ ONLY")
    else:
        await conn.exec_driver_sql("BEGIN")
        await conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        await conn.exec_driver_sql(f"SET LOCAL statement_timeout = {int(TIMEOUT_SECONDS * 1000)}")


def _plain(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else str(value)
    if isinstance(value, (decimal.Decimal, datetime.date, datetime.datetime, datetime.time, datetime.timedelta, uuid.UUID)):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    return str(value)


def _scrub(message: str, url: str) -> str:
    """The first line of a database message with everything that identifies the connection removed."""
    try:
        parsed = make_url(url)
        secrets = [url, parsed.password, parsed.username, parsed.host, parsed.database]
    except Exception:
        secrets = [url]
    line = (message or "").strip().splitlines()[0] if (message or "").strip() else ""
    for secret in sorted((item for item in secrets if item), key=len, reverse=True):
        line = line.replace(str(secret), "***")
    return line[:200]


@dataclass
class Answer:
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool


async def _fetch(engine: AsyncEngine, statement: str, dialect: str, limit: int) -> Answer:
    async with engine.connect() as raw:
        conn = await raw.execution_options(isolation_level="AUTOCOMMIT")
        try:
            await _start_read_only(conn, dialect)
            result = await conn.execute(text(statement))
            columns = list(result.keys())
            rows = [[_plain(item) for item in row] for row in result.fetchmany(limit + 1)]
        finally:
            try:
                await conn.exec_driver_sql("ROLLBACK")  # always: nothing is ever committed
            except Exception:
                pass
    return Answer(columns, rows[:limit], len(rows) > limit)


async def run(connection: ApiConnection, sql: str) -> dict:
    """Check and run one query with the connection's row limit. Failures come back as a short error."""
    url = connection.token
    try:
        dialect, driver_url = parse_url(url)
        tree = check(sql, connection.query_fields, dialect)
    except Refused as exc:
        return {"error": str(exc)}
    limit = max(1, min(int(connection.row_limit or DEFAULT_ROW_LIMIT), MAX_ROW_LIMIT))
    # The limit is applied around the query, so it also holds for a query that has none or a larger one.
    statement = exp.select("*").from_(tree.subquery("_q")).limit(limit + 1).sql(dialect=dialect)
    engine = None
    try:
        engine = make_engine(driver_url)
        answer = await asyncio.wait_for(_fetch(engine, statement, dialect, limit), timeout=TIMEOUT_SECONDS)
    except (TimeoutError, asyncio.TimeoutError):
        return {"error": f"The query took longer than {TIMEOUT_SECONDS:g} seconds and was stopped. Make it narrower."}
    except Exception as exc:
        detail = _scrub(str(getattr(exc, "orig", None) or exc), driver_url)
        return {"error": f"Database error ({type(exc).__name__}): {detail}" if detail else f"Database error ({type(exc).__name__})."}
    finally:
        if engine is not None:
            try:
                await engine.dispose()
            except Exception:
                pass
    result: dict[str, Any] = {"columns": answer.columns, "rows": answer.rows, "row_count": len(answer.rows), "truncated": answer.truncated}
    if answer.truncated:
        result["note"] = f"PARTIAL: only the first {limit} rows are shown. Narrow the query or add filters."
    return result
