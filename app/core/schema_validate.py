"""JSON-schema checks for tool arguments. Covers the subset the tools declare."""

from __future__ import annotations

from typing import Any


class SchemaError(ValueError):
    pass


def filter_and_validate(schema: dict[str, Any], args: dict[str, Any] | None) -> dict[str, Any]:
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise SchemaError("Tool arguments must be an object.")
    properties = schema.get("properties") or {}
    required = schema.get("required") or []
    cleaned: dict[str, Any] = {}
    for key, value in args.items():
        if key not in properties or value is None:
            continue
        _check_type(key, value, properties[key])
        cleaned[key] = value
    missing = [name for name in required if name not in cleaned]
    if missing:
        raise SchemaError("Missing required arguments: " + ", ".join(missing))
    return cleaned


def _check_type(key: str, value: Any, spec: dict[str, Any]) -> None:
    expected = spec.get("type")
    if expected is None:
        return
    if not _matches(value, expected):
        raise SchemaError(f"Argument '{key}' must be {expected}.")
    enum = spec.get("enum")
    if enum is not None and value not in enum:
        raise SchemaError(f"Argument '{key}' must be one of: {', '.join(map(str, enum))}.")


def _matches(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True
