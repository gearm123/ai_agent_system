"""Parameter schemas for the five basic source tools.

The source enum on a live declaration contains only the sources that agent may use.
"""

from __future__ import annotations

OPERATIONS = ("search_knowledge", "search_items", "list_items", "read_item", "read_items", "find_in_item")

ITEM_TYPES = (
    "pdf",
    "docx",
    "xlsx",
    "csv",
    "txt",
    "google_doc",
    "google_sheet",
    "slides",
    "photo",
    "email",
    "web_page",
    "event",
    "attachment",
    "notebook",
    "other",
)

DESCRIPTIONS = {
    "search_knowledge": (
        "Search company documents by meaning. Use search_items or find_in_item first; use this only when "
        "keyword search finds nothing relevant or the question is in a different language from the documents. "
        "A match only tells you where to look: always open the item with read_item or find_in_item and answer "
        "from the item's text, citing the item. Returns the most relevant passages with their source item."
    ),
    "search_items": (
        "Find items in a data source by keywords and filters. Use when the user mentions specific names, "
        "codes, numbers, senders or titles. To browse by type, folder, or date without keywords, use list_items. "
        "query can be omitted when a filter is set. "
        "If results are poor, retry with synonyms and Hebrew terms before concluding."
    ),
    "list_items": (
        "List items in a data source by filters only (no keywords), with paging. Use this, not search_items, "
        "to browse by type, folder, or date. Examples: all files in a folder, all emails from last week, "
        "or the attachments of an email (parent = the email's item_id)."
    ),
    "read_item": (
        "For a specific value or setting in a known file, use find_in_item instead; "
        "read the whole file only for summaries, reviews and comparisons. "
        "Read the content of one item as text, using an item_id returned by another tool. "
        "Use when passages or snippets are not enough. "
        "Set full to true to read the whole file, up to 80000 characters. "
        "If the result has continue_from, call again with offset set to that value to read the next part."
    ),
    "read_items": (
        "Read several items at once (up to 5), e.g. to compare quotes or contracts. "
        "Each item is truncated on its own and keeps its own character range."
    ),
    "find_in_item": (
        "Use short terms as they appear in the file, e.g. lr, learning_rate, loss, criterion."
    ),
}


def describe_parameters(sources: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "source": {
                "type": "string",
                "enum": list(sources),
                "description": "Which data source to describe",
            },
            "path": {
                "type": "string",
                "description": "Optional folder path. Leave empty for the whole source.",
            },
        },
        "required": ["source"],
    }


def _item_type_field() -> dict:
    return {
        "type": "string",
        "enum": list(ITEM_TYPES),
        "description": "Leave empty unless the user asks for a specific file type.",
    }


def tool_name(operation: str, source: str) -> str:
    return f"{operation}_{source}"


def operation_of(name: str) -> str | None:
    for operation in sorted(OPERATIONS, key=len, reverse=True):
        if name.startswith(operation + "_"):
            return operation
    return None


def source_of(name: str) -> str | None:
    operation = operation_of(name)
    if operation is None:
        return None
    return name[len(operation) + 1 :]


def parameters(operation: str, sources: list[str]) -> dict:
    enum = list(sources)
    if operation == "search_knowledge":
        return {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What you are looking for, in natural language"},
                "sources": {
                    "type": "array",
                    "items": {"type": "string", "enum": enum},
                    "description": "Limit to these sources (default: all allowed)",
                },
                "date_from": {"type": "string", "description": "ISO date, optional"},
                "date_to": {"type": "string", "description": "ISO date, optional"},
                "item_type": _item_type_field(),
                "top_k": {"type": "integer", "description": "Number of passages, default 5, max 15"},
            },
            "required": ["query"],
        }
    if operation == "search_items":
        return {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords. Omit this and use list_items when browsing by type, folder, or date only.",
                },
                "date_from": {"type": "string", "description": "ISO date, optional. For mail this is after:"},
                "date_to": {"type": "string", "description": "ISO date, optional. For mail this is before:"},
                "item_type": _item_type_field(),
                "parent": {"type": "string", "description": "The folder."},
                "author": {"type": "string", "description": "Owner or sender. For mail, pass the person here, not inside query."},
                "limit": {"type": "integer", "description": "Default 10, max 50"},
            },
            "required": [],
        }
    if operation == "list_items":
        return {
            "type": "object",
            "properties": {
                "parent": {"type": "string", "description": "The folder."},
                "date_from": {"type": "string"},
                "date_to": {"type": "string"},
                "item_type": _item_type_field(),
                "author": {"type": "string"},
                "limit": {"type": "integer", "description": "Default 25, max 100"},
                "cursor": {"type": "string", "description": "From the previous call, to get the next page"},
            },
            "required": [],
        }
    if operation == "find_in_item":
        return {
            "type": "object",
            "properties": {
                "item_id": {
                    "type": "string",
                    "description": "The item_id from an earlier result, or the item's name.",
                },
                "query": {
                    "type": "string",
                    "description": "Short terms as they appear in the file, e.g. lr, learning_rate, loss, criterion.",
                },
                "regex": {"type": "boolean", "description": "Treat query as a regular expression. Default false."},
                "context_lines": {
                    "type": "integer",
                    "description": "Lines of context around a match in code or text. Default 10. A notebook returns the whole cell.",
                },
            },
            "required": ["item_id", "query"],
        }
    if operation == "read_item":
        return {
            "type": "object",
            "properties": {
                "item_id": {
                    "type": "string",
                    "description": "The item_id from an earlier result, or the item's name.",
                },
                "offset": {"type": "integer", "description": "Character offset. Use continue_from from the previous read."},
                "max_chars": {"type": "integer", "description": "Optional limit, default 15000. A full read can return up to 80000."},
                "full": {"type": "boolean", "description": "Read the whole file, up to 80000 characters."},
            },
            "required": ["item_id"],
        }
    return {
        "type": "object",
        "properties": {
            "item_ids": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 5,
                "description": "Item ids from earlier results, or item names.",
            },
        },
        "required": ["item_ids"],
    }
