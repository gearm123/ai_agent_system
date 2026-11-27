from types import SimpleNamespace

from app.config import normalize_database_url
from app.core.context_builder import build_system_instruction
from app.core.types import AgentConfig, AgentPermissions
from tests.conftest import make_settings
from app.core.registry import Registry, ToolSpec
from app.core.schema_validate import SchemaError, filter_and_validate
from app.tools.utilities import safe_calculate
import pytest


def test_system_instruction_is_the_agent_text_plus_notes():
    agent = AgentConfig(
        name="office-assistant",
        title="Office",
        description="",
        model="gemini-2.5-flash",
        instructions="You are the office assistant of {company_name}.",
        tools=["get_order"],
        max_steps=8,
        memory_enabled=True,
        temperature=None,
        permissions=AgentPermissions(),
    )
    settings = make_settings(company_name="the plant")
    note = SimpleNamespace(content="Acme invoices need Yossi's approval")
    text = build_system_instruction(agent, settings, [note])
    assert text == (
        "You are the office assistant of the plant.\n\n"
        "Relevant notes:\n"
        "- Acme invoices need Yossi's approval"
    )
    assert build_system_instruction(agent, settings, []) == "You are the office assistant of the plant."


def test_normalize_render_and_sqlite_urls():
    assert normalize_database_url("postgres://user:pass@host/db").startswith("postgresql+psycopg://")
    assert normalize_database_url("postgresql://user@host/db").startswith("postgresql+psycopg://")
    assert normalize_database_url("sqlite:///./local.db") == "sqlite+aiosqlite:///./local.db"
    assert normalize_database_url("") == "sqlite+aiosqlite:///./bot_system.db"


def test_schema_requires_fields_and_rejects_bad_types():
    schema = {
        "type": "object",
        "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
        "required": ["query"],
    }
    assert filter_and_validate(schema, {"query": "valve", "limit": 2, "extra": 1}) == {
        "query": "valve",
        "limit": 2,
    }
    with pytest.raises(SchemaError):
        filter_and_validate(schema, {"limit": 2})
    with pytest.raises(SchemaError):
        filter_and_validate(schema, {"query": "valve", "limit": True})


def test_calculator_allows_arithmetic_only():
    assert safe_calculate("(10000 - 9800) / 10000") == pytest.approx(0.02)
    assert safe_calculate("2 ** 3") == 8
    with pytest.raises(ValueError):
        safe_calculate("__import__('os')")
    with pytest.raises(ValueError):
        safe_calculate("1 / 0")


def test_company_write_is_a_side_effect_and_get_is_not():
    spec = ToolSpec(
        name="company_api_request",
        description="",
        parameters={},
        implementation=None,
        side_effect=False,
    )
    registry = Registry()
    registry.register(spec)
    assert spec.effects({"method": "GET", "path": "/orders"}) is False
    assert spec.effects({"method": "POST", "path": "/orders"}) is True
