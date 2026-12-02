from types import SimpleNamespace

from app.llm.history import from_gemini_response, to_gemini_contents, trim_history
from app.llm.keyboard import english_from_hebrew_layout


def message(role, kind, **content):
    return SimpleNamespace(role=role, type=kind, content=content)


def test_trim_starts_on_a_user_message_and_keeps_the_tool_pair():
    rows = [
        message("user", "text", text="first"),
        message("model", "function_call", id="1", name="get_order", args={"order_id": "ORD-1"}),
        message("tool", "function_response", id="1", name="get_order", result={"order": {}}),
        message("user", "text", text="second"),
        message("model", "function_call", id="2", name="get_customer", args={}),
        message("tool", "function_response", id="2", name="get_customer", result={"customer": {}}),
    ]
    trimmed = trim_history(rows, limit=4)
    assert trimmed[0].content["text"] == "second"
    assert [row.type for row in trimmed] == ["text", "function_call", "function_response"]
    assert trimmed[1].content["id"] == trimmed[2].content["id"]


def test_trim_keeps_short_history():
    rows = [message("user", "text", text="only")]
    assert trim_history(rows, 40) == rows


def test_a_provider_error_is_not_replayed_as_the_assistant():
    rows = [
        message("user", "text", text="hello"),
        message("model", "notice", text="I could not complete this request. Please try again."),
        message("model", "text", text="I could not complete this request. 402 RESOURCE_EXHAUSTED"),
        message("user", "text", text="what files do I have?"),
    ]
    contents = to_gemini_contents(rows)
    text = " ".join(part.text or "" for item in contents for part in item.parts)
    assert "RESOURCE_EXHAUSTED" not in text
    assert "Please try again" not in text
    assert "what files do I have?" in text
    rows = [
        message("model", "text", text="old"),
        message("staff", "text", text="We'll look at the refund.", author_id="dana", author_name="Dana"),
    ]
    trimmed = trim_history(rows, limit=2)
    assert trimmed[0].role == "staff"
    contents = to_gemini_contents(trimmed)
    assert contents[0].role == "model"
    assert contents[0].parts[0].text == "[Team member Dana]: We'll look at the refund."


def test_event_is_shown_as_a_system_notice():
    rows = [
        message("model", "text", text="old"),
        message("user", "event", text="Reminder is due: invoice INV-1."),
    ]
    trimmed = trim_history(rows, limit=2)
    assert trimmed[0].type == "event"
    contents = to_gemini_contents(trimmed)
    assert contents[0].role == "user"
    assert contents[0].parts[0].text == "[System event] Reminder is due: invoice INV-1."


def test_attached_document_is_part_of_the_user_turn():
    rows = [
        message(
            "user",
            "text",
            text="What does this say?",
            documents=[{"name": "Travel policy.docx", "text": "Receipts are required over 100 ILS."}],
        )
    ]
    contents = to_gemini_contents(rows)
    assert contents[0].role == "user"
    assert contents[0].parts[0].text == "What does this say?"
    assert "Travel policy.docx" in contents[0].parts[1].text
    assert "Receipts are required" in contents[0].parts[1].text


def test_convert_history_round_trip_shape():
    rows = [
        message("user", "text", text="What is open?"),
        message("model", "function_call", id="abc", name="get_open_invoices", args={"overdue_only": True}),
        message("tool", "function_response", id="abc", name="get_open_invoices", result={"invoices": []}),
        message("model", "text", text="Nothing is overdue."),
    ]
    contents = to_gemini_contents(rows)
    assert [item.role for item in contents] == ["user", "model", "user", "model"]
    assert contents[0].parts[0].text == "What is open?"
    assert contents[1].parts[0].function_call.name == "get_open_invoices"
    assert contents[2].parts[0].function_response.name == "get_open_invoices"


def test_from_gemini_response_reads_text_and_calls():
    function_call = SimpleNamespace(name="calculate", args={"expression": "1+1"}, id="c1")
    response = SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=SimpleNamespace(
                    parts=[
                        SimpleNamespace(text=None, function_call=function_call),
                        SimpleNamespace(text="working", function_call=None),
                    ]
                )
            )
        ],
        text=None,
    )
    messages = from_gemini_response(response)
    assert messages[0].type == "function_call"
    assert messages[0].content["name"] == "calculate"
    assert messages[0].content["id"] == "c1"
    assert messages[1].type == "aside"
    assert messages[1].content["text"] == "working"
    hidden = to_gemini_contents([message("user", "text", text="go"), messages[1]])
    assert "working" not in " ".join(part.text or "" for item in hidden for part in item.parts)


def test_old_tool_results_are_shortened_and_the_current_run_stays_full():
    old = message(
        "tool",
        "function_response",
        id="1",
        name="read_item_drive",
        result={
            "name": "thesis_pipeline.ipynb",
            "source": "drive",
            "parent": "Colab Notebooks",
            "date": "2026-08-28",
            "item_id": "nb-12345678",
            "item_type": "application/vnd.google.colaboratory",
            "text": "x" * 5000,
        },
    )
    old.run_id = "run-old"
    current = message(
        "tool",
        "function_response",
        id="2",
        name="list_items_gmail",
        result={"items": [{"name": "Welcome"}]},
    )
    current.run_id = "run-new"
    contents = to_gemini_contents(
        [
            message("user", "text", text="first"),
            old,
            message("user", "text", text="second"),
            current,
        ]
    )
    old_response = contents[1].parts[0].function_response.response
    assert "thesis_pipeline.ipynb | drive | Colab Notebooks | 2026-08-28 | nb-12345678" in old_response["note"]
    assert "x" * 20 not in old_response["note"]
    assert contents[3].parts[0].function_response.response["items"][0]["name"] == "Welcome"


def test_hebrew_keyboard_english_is_shown_to_the_model_with_the_original():
    typed = "בשמ טםו דקק צט עצשןך קצשןךד מם'?"
    assert english_from_hebrew_layout(typed) == "can you see my gmail emails now?"
    contents = to_gemini_contents([message("user", "text", text=typed)])
    text = contents[0].parts[0].text
    assert typed in text
    assert "English keys: can you see my gmail emails now?" in text
    assert english_from_hebrew_layout("מה שלומך היום") is None
