"""Large tool results are shrunk for the model only. Everything else keeps the raw result."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app.core.result_shaper import shape_result, shaping_kind
from app.db.models import ChangeRecord, Message, SourceItem
from app.knowledge.sync import sync_customer
from tests.support.drive import MemoryDrive, install
from tests.support.factory import seed_companies
from tests.test_change_decisions import _decide, _run, _staff
from tests.test_sync_catalog import CatalogGemini
from tests.test_write_policy import UPDATE, backend  # noqa: F401
from tests.conftest import make_settings

LIMITS = {"max_chars": 12000, "max_items": 50, "max_string": 1000}


def shape(result, kind="api", args=None, **limits):
    return shape_result(result, kind=kind, args=args or {}, **{**LIMITS, **limits})


def size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False))


def orders_page(count: int = 120) -> dict:
    """One page of orders as a business API returns it: many empty fields and a long note."""
    return {
        "data": [
            {
                "id": 5000 + index,
                "number": f"ORD-{5000 + index}",
                "status": "confirmed",
                "customer": {"id": index, "name": f"Customer {index} Ltd", "vat_id": None, "tags": []},
                "total": 1234.5,
                "currency": "ILS",
                "discount": None,
                "coupon": "",
                "metadata": {},
                "lines": [{"sku": f"SKU-{line}", "qty": line + 1, "price": 99.9, "note": ""} for line in range(3)],
                "internal_note": "Called the customer about delivery. " * (60 if index % 10 == 0 else 1),
            }
            for index in range(count)
        ],
        "page": 1,
        "limit": count,
        "next_cursor": "eyJpZCI6NTEyMH0",
    }


def test_nulls_and_empties_are_dropped_but_rows_keep_their_columns():
    shaped, cut = shape({"a": None, "b": "", "c": [], "d": {}, "e": 0, "f": False, "g": {"h": [None, {}]}, "i": "x"})
    assert shaped == {"e": 0, "f": False, "i": "x"} and not cut
    rows, _ = shape({"columns": ["a", "b", "c"], "rows": [[1, None, ""]], "truncated": False}, kind="sql")
    assert rows == {"columns": ["a", "b", "c"], "rows": [[1, None, ""]], "truncated": False}


def test_a_long_string_is_cut_with_a_marker():
    shaped, cut = shape({"body": "x" * 2500})
    assert cut and shaped["body"] == "x" * 1000 + "… [cut 1500 characters]"
    assert shaped["truncated"] is True


def test_a_long_list_is_cut_with_the_count_and_a_paging_hint():
    result = {"items": [{"id": index} for index in range(80)], "next_cursor": "abc"}
    shaped, cut = shape(result, args={"params": {"page": 1, "limit": 80}})
    assert cut and len(shaped["items"]) == 50
    note = shaped["shaping_note"]
    assert "80 in total, more exist" in note and "next page or a narrower filter" in note
    assert "page, limit, next_cursor" in note
    sql, _ = shape({"columns": ["id"], "rows": [[index] for index in range(80)]}, kind="sql")
    assert len(sql["rows"]) == 50 and "LIMIT and OFFSET" in sql["shaping_note"]


@pytest.mark.parametrize(
    "result",
    [
        orders_page(),
        {"rows": [{f"field_{key}": "v" * 900 for key in range(40)}]},
        {f"key_{index}": index for index in range(5000)},
    ],
)
def test_an_oversized_result_fits_the_limit_and_is_valid_json(result):
    shaped, cut = shape(result)
    assert cut and size(shaped) <= 12000
    assert json.loads(json.dumps(shaped)) == shaped
    assert "cut to fit 12000 characters" in shaped["shaping_note"]


def test_small_results_are_unchanged():
    result = {"order": {"id": 1, "status": "paid", "lines": [{"sku": "A", "qty": 2}]}}
    assert shape(result) == (result, False)
    text = {"output": '{"a":1,  "b":2}'}  # connected tools: not even re-formatted
    assert shape(text, kind="mcp") == (text, False)


def test_connected_tool_text_is_shaped_inside_its_json_and_plain_text_only_by_total_size():
    as_json = {"output": json.dumps([{"id": index, "gone": None} for index in range(60)])}
    shaped, _ = shape(as_json, kind="mcp")
    assert shaped["output"][0] == {"id": 0} and len(shaped["output"]) == 50
    plain = {"output": "line of text\n" * 300}
    assert shape(plain, kind="mcp") == (plain, False)
    huge, cut = shape({"output": "z" * 40000}, kind="mcp")
    assert cut and size(huge) <= 12000 and len(huge["output"]) > 10000


def test_only_company_connected_and_source_tools_are_shaped():
    assert shaping_kind("company_api_request", {"method": "GET"}, False) == "api"
    assert shaping_kind("api_shop_request", {"sql": "SELECT 1"}, False) == "sql"
    assert shaping_kind("crm__lookup", {}, True) == "mcp"
    assert shaping_kind("search_items_outlook_mail", {}, False) == "source"
    assert shaping_kind("read_item_drive", {}, False) is None  # paged file reads keep their text
    assert shaping_kind("delegate_to_agent", {}, False) is None


def test_the_large_fixture_shrinks():
    result = orders_page()
    shaped, _ = shape(result)
    print(f"\nlarge fixture: {size(result)} -> {size(shaped)} characters")
    assert size(result) > 60000 and size(shaped) <= 12000
    assert shaped["data"][0]["id"] == 5000 and shaped["next_cursor"]


@pytest.mark.asyncio
async def test_a_write_record_and_its_revert_use_the_full_raw_response(api, backend):
    backend.lead.update({"history": [{"n": index, "x": None} for index in range(200)], "notes": "n" * 5000, "gone": None})
    raw = json.loads(json.dumps(backend.lead))
    client, application = api
    headers = await _staff(application)
    message = await _run(client, application, headers, UPDATE)
    async with application.state.session_factory() as session:
        change = (await session.execute(select(ChangeRecord))).scalar_one()
        saved = (await session.execute(select(Message).where(Message.type == "function_response"))).scalar_one()
    assert change.before == {"lead": raw}
    assert change.after == {"lead": {**raw, "status": "contacted"}}
    shown = saved.content["result"]
    assert len(shown["lead"]["history"]) == 50 and len(shown["lead"]["notes"]) < 1100 and "gone" not in shown["lead"]
    assert shown["write_status"]
    sent = [
        part.function_response.response
        for content in application.state.gemini.calls[-1]["contents"]
        for part in content.parts or []
        if part.function_response
    ]
    assert sent == [shown]
    done = await _decide(client, headers, message, "reject")
    assert [item["outcome"] for item in done.json()["content"]["items"]] == ["reverted"]
    assert backend.lead == raw


@pytest.mark.asyncio
async def test_catalog_sync_is_not_affected(session, monkeypatch):
    await seed_companies(session)
    files = [
        {
            "id": f"inv-{index}",
            "name": f"invoice_{index}.txt",
            "folder": "Invoices",
            "folder_id": "folder-invoices",
            "mimeType": "text/plain",
            "modifiedTime": "2026-03-01T10:00:00Z",
            "text": "Invoice. " * 300,
            "data": ("Invoice. " * 300).encode(),
        }
        for index in range(8)
    ]
    MemoryDrive.reset(files)
    install(monkeypatch)
    settings = make_settings(
        semantic_search_enabled=False, tool_result_max_chars=500, tool_result_max_items=2, tool_result_max_string=10
    )
    done = await sync_customer(session, settings, CatalogGemini([]), "acme_test", "drive")
    assert done["sources"]["drive"]["processed"] == 8
    rows = list((await session.execute(select(SourceItem).where(SourceItem.customer_id == "acme_test"))).scalars())
    assert len(rows) == 8 and all(row.summary == "Supplier invoice." for row in rows)
