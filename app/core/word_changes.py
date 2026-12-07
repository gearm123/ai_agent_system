"""Word writes in the change log: the version id before the write, the summary line, and the undo.

Rejecting a change restores the OneDrive version the file had before the write, but only while the file is still at
the version the write produced; otherwise someone saved since, it is a conflict and nothing is overwritten.
Creating a file is not undone, because these tools never delete files.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.connectors.microsoft_word import WordClient, WordLocked, WordRefused
from app.core.changes import ChangePlan
from app.core.write_paths import WORD_WRITE_TOOLS  # noqa: F401

logger = logging.getLogger(__name__)

RESTORE_VERSION = "WORD_RESTORE_VERSION"


async def prepare(ctx: Any, tool: str, args: dict[str, Any]) -> ChangePlan:
    """Note the version the file is at now. Without a version to go back to, the write does not run."""
    if tool == "word_create_document":
        return ChangePlan(before={"kind": "create"})
    client = WordClient(ctx.settings)
    try:
        before = await asyncio.wait_for(
            asyncio.to_thread(_snapshot, client, ctx.settings.microsoft_folders, args), timeout=ctx.settings.tool_timeout_seconds
        )
    except (WordRefused, WordLocked) as exc:
        return ChangePlan(error=str(exc))
    except Exception as exc:
        logger.info("Word snapshot failed: %s", type(exc).__name__)
        return ChangePlan(error=f"The document could not be read first, so nothing was changed. {exc}")
    return ChangePlan(before=before, reversible=True)


def _snapshot(client: WordClient, limits: dict, args: dict[str, Any]) -> dict:
    drive, item, name, _meta = client.open_file(str(args.get("file_id") or ""), limits)
    version = client.current_version(drive, item)
    if not version:
        raise WordRefused("This file has no version history, so the change could not be undone. Nothing was changed.")
    return {"kind": "edit", "file": f"{drive}:{item}", "name": name, "version": version}


def target(args: dict[str, Any], response: Any, before: Any) -> str:
    return str((response or {}).get("name") or (before or {}).get("name") or args.get("name") or args.get("file_id") or "")


def undo(plan: ChangePlan, response: Any) -> tuple[str | None, str | None]:
    before = plan.before or {}
    if not plan.reversible or before.get("kind") != "edit":
        return None, None
    if not isinstance(response, dict) or not response.get("version") or response["version"] == before.get("version"):
        return None, None  # no new version was made, so there is nothing to go back to
    return RESTORE_VERSION, before["file"]


def summary(row: Any) -> str:
    return f"{row.path} · {(row.after or {}).get('change') or 'changed'}"


def restored_line(row: Any) -> str:
    return f"{row.path} restored to its previous version"


async def revert(settings: Any, row: Any) -> tuple[str, str]:
    """Reverted, conflict or failed, with a note."""
    client = WordClient(settings)
    try:
        return await asyncio.to_thread(_revert, client, settings.microsoft_folders, row)
    except (WordLocked, WordRefused) as exc:
        return "failed", str(exc)
    except Exception as exc:
        logger.info("Word revert failed: %s", type(exc).__name__)
        return "failed", f"The document could not be reached. {exc}"[:200]


def _revert(client: WordClient, limits: dict, row: Any) -> tuple[str, str]:
    before, after = row.before or {}, row.after or {}
    drive, item, _name, _meta = client.open_file(row.revert_path, limits)
    if client.current_version(drive, item) != after.get("version"):
        return "conflict", "The document was saved again since."
    client.restore_version(drive, item, str(before["version"]))
    return "reverted", ""
