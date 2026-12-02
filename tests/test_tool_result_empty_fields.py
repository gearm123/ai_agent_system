"""Empty fields in a tool result never reach the model."""

from __future__ import annotations

from types import SimpleNamespace

from app.llm.history import to_gemini_contents


def test_empty_fields_are_dropped_from_what_the_model_sees():
    result = {
        "item_id": "",
        "note": None,
        "items": [{"name": "a.pdf", "item_id": "", "tags": [], "size": 0, "shared": False}],
        "meta": {"owner": None, "folder": "Invoices"},
        "matches": [],
    }
    message = SimpleNamespace(
        role="tool", type="function_response", content={"id": "c1", "name": "search_items_drive", "result": result}
    )
    part = to_gemini_contents([message])[0].parts[0]
    assert part.function_response.response == {
        "items": [{"name": "a.pdf", "size": 0, "shared": False}],
        "meta": {"folder": "Invoices"},
    }
    assert result["item_id"] == "" and result["matches"] == []
