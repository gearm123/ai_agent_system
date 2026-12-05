"""describe_source: the stored map, or a live folder listing when none exists yet."""

from __future__ import annotations

from app.core.permissions import folder_allowed, scoped_customer_id
from app.core.types import ToolContext
from app.knowledge.catalog import describe_view, folders_view
from app.tools.basic.common import FOLDER_ONLY, append_note


async def describe_source(ctx: ToolContext, source: str, path: str | None = None) -> dict:
    if source not in ctx.data_sources:
        return {"error": "This agent cannot access that source.", "allowed_sources": list(ctx.data_sources)}
    if source == "company_records" and ctx.permissions.record_folders is not None:
        return await folders_view(ctx.session, ctx.customer_id, source, ctx.permissions.record_folders, path)
    limited = source == "drive" and bool(ctx.settings.drive_folders)
    if limited and not ctx.permissions.drive_folders:
        return {"source": "drive", "folders": [], "entities": [], "recent": [], "note": "This agent has no Drive folders."}
    folder = (path or "").strip().strip("/").split("/")[0]
    if limited and folder:
        denied = folder_allowed(ctx, folder)
        if denied:
            return denied
    buyer = ""
    if source == "uploads" and ctx.permissions.enforce_customer_scope:
        scoped, error = scoped_customer_id(ctx, None)
        if error:
            return error
        buyer = scoped or ""
    view = await describe_view(
        ctx.session,
        ctx.settings,
        customer_id=ctx.customer_id,
        source=source,
        path=path,
        drive_folders=list(ctx.permissions.drive_folders) if limited else None,
        buyer=buyer,
    )
    if (path or "").strip() and isinstance(view, dict) and not view.get("error"):
        append_note(view, FOLDER_ONLY)
    return view
