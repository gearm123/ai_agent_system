"""Customer scope and folder allow lists enforced in code."""

from __future__ import annotations

from app.core.types import ToolContext


def scoped_customer_id(ctx: ToolContext, requested: str | None) -> tuple[str | None, dict | None]:
    """Return the customer filter to apply, or an error dict.

    Customer-support agents ignore any customer id the model supplies and use
    ``context.customer_id`` only.
    """
    if not ctx.permissions.enforce_customer_scope:
        return requested, None
    actual = str((ctx.context or {}).get("customer_id") or "").strip()
    if not actual:
        return None, {"error": "context.customer_id is required for this agent"}
    return actual, None


def folder_allowed(ctx: ToolContext, folder_key: str | None) -> dict | None:
    if drive_scope_of(ctx.settings) != "selected":
        return None
    if not folder_key or not ctx.settings.drive_folders:
        return None
    allowed = set(ctx.permissions.drive_folders)
    if folder_key not in allowed:
        return {"error": f"This agent cannot access the '{folder_key}' folder."}
    return None


def drive_scope_of(settings) -> str:
    """selected when the company set folder limits, otherwise all of the connected account."""
    return "selected" if getattr(settings, "drive_folders", None) else "all"


def allowed_folder_ids(ctx: ToolContext) -> dict[str, str]:
    folders = ctx.settings.drive_folders
    allowed = set(ctx.permissions.drive_folders)
    return {key: value for key, value in folders.items() if key in allowed}


def path_allowed(ctx: ToolContext, path: str) -> bool:
    allowed = ctx.permissions.company_api_paths or list(getattr(ctx.settings, "company_api_paths", None) or [])
    if not allowed:
        return False
    normalized = path if path.startswith("/") else f"/{path}"
    for entry in allowed:
        prefix = entry if entry.startswith("/") else f"/{entry}"
        if normalized == prefix or normalized.startswith(prefix.rstrip("/") + "/"):
            return True
    return False
