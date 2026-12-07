"""Word tools: create a document, fill placeholders, replace text and append a paragraph in .docx files in OneDrive.

The whole file is downloaded, only the targeted text is changed, and it is uploaded as a new version of the same
file. Nothing here deletes a file. Writes wait for approval by default and can be rejected afterwards, which
restores the previous OneDrive version: see app/core/word_changes.py.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from typing import Any

from app.connectors.microsoft_drive import join_id
from app.connectors.microsoft_graph import GraphNotConfigured
from app.connectors.microsoft_word import (
    WordClient,
    WordLocked,
    WordRefused,
    fill_placeholders,
    leftover_placeholders,
    open_document,
    replace_text,
    to_bytes,
)
from app.core.registry import Registry, ToolSpec
from app.core.types import ToolContext
from app.core.write_paths import WORD_WRITE_TOOLS

NOT_CONFIGURED = {"error": "OneDrive is not configured"}
_S = {"type": "string"}
FILE = {**_S, "description": "The document's item_id from the OneDrive tools, such as b!abc:01XYZ. Only .docx files."}
VALUES = {"type": "object", "description": "Placeholder name to text: {\"client_name\": \"Cohen\"} fills {{client_name}}."}
_RULES = " The file is changed as a new version. Depending on the company's write rules it runs now, waits for approval, or is refused."


def register(registry: Registry) -> None:
    for name, description, properties, required, implementation in (
        (
            "word_create_document",
            "Create a new Word document in a OneDrive folder: blank, or a copy of a template .docx whose {{placeholders}} are filled from values. It never replaces an existing file." + _RULES,
            {
                "folder_id": {**_S, "description": "The folder's item_id from the OneDrive tools."},
                "name": {**_S, "description": "File name, such as Contract_Cohen.docx."},
                "template_id": {**_S, "description": "Optional template .docx item_id."},
                "values": VALUES,
                "text": {**_S, "description": "Optional first paragraph of a blank document."},
            },
            ["folder_id", "name"],
            word_create_document,
        ),
        (
            "word_fill_placeholders",
            "Fill {{placeholders}} in an existing Word document. The old version is kept so the change can be rejected." + _RULES,
            {"file_id": FILE, "values": VALUES},
            ["file_id", "values"],
            word_fill_placeholders,
        ),
        (
            "word_replace_text",
            "Replace every occurrence of some text in a Word document. The old version is kept so the change can be rejected." + _RULES,
            {"file_id": FILE, "find": {**_S, "description": "Text to find, exactly."}, "replace": {**_S, "description": "Replacement text."}},
            ["file_id", "find", "replace"],
            word_replace_text,
        ),
        (
            "word_append_paragraph",
            "Add a paragraph at the end of a Word document. The old version is kept so the change can be rejected." + _RULES,
            {"file_id": FILE, "text": {**_S, "description": "The paragraph."}, "style": {**_S, "description": "Optional existing style name, such as Heading 1."}},
            ["file_id", "text"],
            word_append_paragraph,
        ),
    ):
        registry.register(ToolSpec(
            name=name,
            description=description,
            parameters={"type": "object", "properties": properties, "required": required},
            implementation=implementation,
            side_effect=True,
            timeout=120,
        ))
    assert {spec for spec in WORD_WRITE_TOOLS} == {
        "word_create_document", "word_fill_placeholders", "word_replace_text", "word_append_paragraph"
    }


_CHECK_ONLY: ContextVar[bool] = ContextVar("word_check_only", default=False)


async def refusal(ctx: ToolContext, tool: str, args: dict[str, Any]) -> str | None:
    """Whether the write could run now: the tool itself, stopping short of saving anything."""
    implementation = {
        "word_create_document": word_create_document, "word_fill_placeholders": word_fill_placeholders,
        "word_replace_text": word_replace_text, "word_append_paragraph": word_append_paragraph,
    }[tool]
    token = _CHECK_ONLY.set(True)
    try:
        result = await asyncio.wait_for(implementation(ctx, **args), timeout=ctx.settings.tool_timeout_seconds)
    finally:
        _CHECK_ONLY.reset(token)
    return result.get("error")


async def _run(ctx: ToolContext, work, args: dict[str, Any]) -> dict:
    client = WordClient(ctx.settings)
    if not client.configured():
        return NOT_CONFIGURED
    try:
        return await asyncio.to_thread(work, client, ctx.settings.microsoft_folders, args)
    except (WordRefused, WordLocked) as exc:
        return {"error": str(exc)}
    except GraphNotConfigured as exc:
        return {"error": str(exc) or NOT_CONFIGURED["error"]}
    except Exception as exc:
        return {"error": f"Word failed: {exc}"}


def _values(args: dict[str, Any]) -> dict[str, Any]:
    values = args.get("values")
    if not isinstance(values, dict) or not values:
        raise WordRefused("values must name the placeholders to fill, such as {\"client_name\": \"Cohen\"}.")
    if any(isinstance(item, (dict, list)) for item in values.values()):
        raise WordRefused("Each value must be text, a number or true/false.")
    return values


def _edit(client: WordClient, limits: dict, file_id: str, change) -> dict:
    """Download, change with python-docx, upload as a new version. change(document) returns the words for the history."""
    drive, item, name, meta = client.open_file(file_id, limits)
    document = open_document(client.download(drive, item))
    words = change(document)
    if _CHECK_ONLY.get():
        if not client.current_version(drive, item):
            raise WordRefused("This file has no version history, so the change could not be undone. Nothing was changed.")
        return {}
    client.upload(drive, item, to_bytes(document), meta.get("eTag"))
    version = client.current_version(drive, item)
    return {"status": "updated", "file": join_id(drive, item), "name": name, "change": words, "version": version}


async def word_create_document(
    ctx: ToolContext, folder_id: str, name: str, template_id: str | None = None,
    values: dict | None = None, text: str | None = None,
) -> dict:
    def work(client, limits, args):
        title = str(args["name"]).strip()
        if not title or any(mark in title for mark in "/\\:*?\"<>|"):
            raise WordRefused("The name must be a plain file name such as Contract_Cohen.docx.")
        if not title.lower().endswith(".docx"):
            title += ".docx"
        drive, folder = client.check_folder(args["folder_id"], limits)
        if args.get("template_id"):
            t_drive, t_item, t_name, _meta = client.open_file(args["template_id"], limits)
            document = open_document(client.download(t_drive, t_item))
            words = f"created from {t_name}"
            if args.get("values"):
                words += f", filled {fill_placeholders(document, _values(args))} placeholders"
        else:
            from docx import Document

            document = Document()
            if args.get("text"):
                document.add_paragraph(str(args["text"]))
            words = "created blank"
        left = leftover_placeholders(document)
        if _CHECK_ONLY.get():
            return {}
        made = client.create(drive, folder, title, to_bytes(document))
        result = {"status": "created", "file": join_id(drive, str(made.get("id") or "")), "name": made.get("name") or title, "change": words}
        if left:
            result["unfilled_placeholders"] = left
        return result

    return await _run(ctx, work, {"folder_id": folder_id, "name": name, "template_id": template_id, "values": values, "text": text})


async def word_fill_placeholders(ctx: ToolContext, file_id: str, values: dict) -> dict:
    def work(client, limits, args):
        left: list[str] = []

        def change(document):
            count = fill_placeholders(document, _values(args))
            if not count:
                raise WordRefused("None of those placeholders are in the document. Nothing was changed.")
            left.extend(leftover_placeholders(document))
            return f"filled {count} placeholder{'' if count == 1 else 's'}"

        result = _edit(client, limits, args["file_id"], change)
        if left:
            result["unfilled_placeholders"] = left
        return result

    return await _run(ctx, work, {"file_id": file_id, "values": values})


async def word_replace_text(ctx: ToolContext, file_id: str, find: str, replace: str) -> dict:
    def work(client, limits, args):
        if not str(args["find"]):
            raise WordRefused("find must not be empty.")

        def change(document):
            count = replace_text(document, str(args["find"]), str(args["replace"]))
            if not count:
                raise WordRefused("That text is not in the document. Nothing was changed.")
            return f"replaced {count} occurrence{'' if count == 1 else 's'}"

        return _edit(client, limits, args["file_id"], change)

    return await _run(ctx, work, {"file_id": file_id, "find": find, "replace": replace})


async def word_append_paragraph(ctx: ToolContext, file_id: str, text: str, style: str | None = None) -> dict:
    def work(client, limits, args):
        def change(document):
            if not str(args["text"]).strip():
                raise WordRefused("text must not be empty.")
            known = {item.name for item in document.styles}
            document.add_paragraph(str(args["text"]), style=args["style"] if args.get("style") in known else None)
            return "added a paragraph"

        return _edit(client, limits, args["file_id"], change)

    return await _run(ctx, work, {"file_id": file_id, "text": text, "style": style})
