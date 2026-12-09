"""Per-company rules for when a staff agent's write runs, waits for approval, or is refused."""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.connectors.api_connections import is_api_tool
from app.core.write_paths import EXCEL_WRITE_TOOLS, GOOGLE_WRITE_TOOLS, OUTLOOK_WRITE_TOOLS, PANE_AUTO_TOOLS, clean_path, match_write, unclear_path

Decision = Literal["auto", "approve", "block"]
# staff: a signed-in person asked, live. visitor: a website or outside customer. automation: everything else.
Caller = Literal["staff", "visitor", "automation"]

CONFIRM_PARAMETERS = {
    "needs_confirmation": {
        "type": "boolean",
        "description": "Set true when the request is ambiguous or you're unsure this is what the user wants.",
    },
    "reason": {"type": "string", "description": "With needs_confirmation, a short reason for the doubt."},
}
BLOCKED_MESSAGE = (
    "This change is not allowed here by the company's write rules. Nothing was changed and no approval was "
    "requested. Tell the user it cannot be done from this chat."
)


class RuleMatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = Field(min_length=1)
    method: str | None = None
    path: str | None = None  # a pattern such as /orders/*; * also crosses "/"


class WriteRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    match: RuleMatch
    decision: Decision


class WritePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default: Literal["approve", "auto"] = "approve"
    rules: list[WriteRule] = Field(default_factory=list)
    approve_deletes: bool = True
    approve_bulk_over: int = Field(default=10, ge=0)


def parse_policy(raw: Any) -> WritePolicy:
    """The stored policy. Anything missing or unreadable means every write waits for approval."""
    try:
        return WritePolicy.model_validate(raw or {})
    except ValidationError:
        return WritePolicy()


def _method(args: dict[str, Any]) -> str:
    return str(args.get("method") or "").strip().upper()


def _matches(rule: WriteRule, tool: str, args: dict[str, Any]) -> bool:
    match = rule.match
    if match.tool != tool:
        return False
    if match.method and match.method.strip().upper() != _method(args):
        return False
    if match.path:
        return fnmatchcase(clean_path(str(args.get("path") or "")), clean_path(match.path))
    return True


def _longest_list(value: Any) -> int:
    if isinstance(value, dict):
        found = 0
        for key, item in value.items():
            if str(key).lower().endswith("ids") and isinstance(item, str):
                found = max(found, len([part for part in item.split(",") if part.strip()]))
            found = max(found, _longest_list(item))
        return found
    if isinstance(value, list):
        return max([len(value), *(_longest_list(item) for item in value)])
    return 0


def record_count(tool: str, args: dict[str, Any]) -> int:
    """How many records one call touches: email recipients, otherwise the longest list sent."""
    if tool == "email_send" or tool in OUTLOOK_WRITE_TOOLS or tool in GOOGLE_WRITE_TOOLS:
        addresses = f"{args.get('to') or ''},{args.get('cc') or ''},{args.get('attendees') or ''}"
        return len([part for part in re.split(r"[,;]", addresses) if part.strip()])
    return max(1, _longest_list(args))


def _decide_graphql(company: Any, tool: str, args: dict[str, Any], caller: Caller, fields: list[str]) -> Decision:
    """A mutation is matched by tool and root field; the strictest field wins. It cannot be undone, so it never
    runs before a person approves it, whatever the rules say."""
    order = {"auto": 0, "approve": 1, "block": 2}
    found = [
        decide_write(company, tool, {"method": "POST", "path": f"/{name}", "body": args.get("variables")}, caller)
        for name in fields or [""]
    ]
    worst = max(found, key=order.__getitem__)
    return "approve" if worst == "auto" else worst


def decide_write(company: Any, tool: str, args: dict[str, Any], caller: Caller) -> Decision:
    if is_api_tool(tool) and "query" in args and "method" not in args:
        from app.connectors.graphql import mutation_fields

        return _decide_graphql(company, tool, args, caller, mutation_fields(args.get("query")))
    if caller == "visitor":
        return "approve"  # a visitor's write always waits for a person
    policy = parse_policy(getattr(company, "write_policy", None))
    decision: Decision | None = next((rule.decision for rule in policy.rules if _matches(rule, tool, args)), None)
    ruled = decision is not None
    if decision is None:
        deletes = policy.approve_deletes and _method(args) == "DELETE"
        if deletes or record_count(tool, args) > policy.approve_bulk_over:
            decision = "approve"
        elif tool in EXCEL_WRITE_TOOLS or tool in PANE_AUTO_TOOLS:
            decision = "auto"  # reviewed afterwards (revertible or tracked), unless a rule says otherwise
        else:
            decision = policy.default
    if decision == "auto":
        # Only a live request from staff may write without a person approving it.
        if caller != "staff" or args.get("needs_confirmation") is True:
            return "approve"
        if is_api_tool(tool) and unclear_path(str(args.get("path") or "")):
            return "approve"
        # What cannot be undone waits for a person, unless a rule names this write. The default is not enough.
        if not ruled and tool not in (*EXCEL_WRITE_TOOLS, *PANE_AUTO_TOOLS) and match_write(company, tool, args) is None:
            return "approve"
    return decision
