"""Word tools against a fake Graph drive: create from template, fill placeholders, revert, locked and protected files."""

from __future__ import annotations

import io
from urllib.parse import unquote

import pytest
from docx import Document
from sqlalchemy import select

from app.connectors.microsoft_word import LOCKED, WordClient, WordLocked, open_document
from app.core.approvals import execute_approval
from app.core.changes import revert_change, summarize_change
from app.core.registry import Registry
from app.core.runner import run_agent
from app.db.models import Approval, ChangeRecord
from app.tools import word
from tests.conftest import make_settings
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_runner import agent_with

pytestmark = pytest.mark.parents("plant")

TOOLS = ("word_create_document", "word_fill_placeholders", "word_replace_text", "word_append_paragraph")
CONTRACT = "b!me:01CONTRACT"


def _docx() -> bytes:
    document = Document()
    paragraph = document.add_paragraph()
    paragraph.add_run("Dear {{cli").bold = True  # Word often splits a placeholder over runs
    paragraph.add_run("ent_name}}, the fee is {{fee}}.")
    document.add_paragraph("Signed {{client_name}}")
    table = document.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "Client: {{client_name}}"
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _text(data: bytes) -> str:
    document = open_document(data)
    cells = [cell.text for table in document.tables for row in table.rows for cell in row.cells]
    return "\n".join([p.text for p in document.paragraphs] + cells)


class FakeDrive(WordClient):
    files: dict = {}
    locked = False

    @classmethod
    def reset(cls) -> None:
        cls.locked = False
        cls.files = {
            "01CONTRACT": {"name": "Contract_Cohen.docx", "versions": [("1.0", _docx())], "parent": "root"},
            "01TEMPLATE": {"name": "Template.docx", "versions": [("1.0", _docx())], "parent": "root"},
            "01LOCKED": {"name": "Busy.docx", "versions": [("1.0", _docx())], "parent": "root", "checkout": True},
            "01SECRET": {"name": "Secret.docx", "versions": [("1.0", b"\xd0\xcf\x11\xe0protected")], "parent": "root"},
            "01HUGE": {"name": "Huge.docx", "versions": [("1.0", _docx())], "parent": "root", "size": 50 * 1024 * 1024},
            "FOLDER": {"name": "Contracts", "versions": [], "parent": "root", "folder": True},
        }

    def configured(self) -> bool:
        return True

    def my_drive(self) -> dict:
        return {"id": "b!me", "name": "OneDrive"}

    def metadata(self, drive_id, item_id):
        row = self.files[item_id]
        meta = {"id": item_id, "name": row["name"], "parentReference": {"id": row["parent"]}, "eTag": "e1",
                "size": row.get("size", len(row["versions"][-1][1]) if row["versions"] else 0)}
        meta["folder" if row.get("folder") else "file"] = {}
        if row.get("checkout"):
            meta["publication"] = {"level": "checkout"}
        return meta

    def download(self, drive_id, item_id):
        return self.files[item_id]["versions"][-1][1]

    def _send(self, method, path, data=None, params=None, etag=None):
        path = unquote(path)
        if path.endswith("/versions"):
            item = path.split("/items/")[1].split("/")[0]
            return {"value": [{"id": v} for v, _ in reversed(self.files[item]["versions"])]}
        if path.endswith("/restoreVersion"):
            item, version = path.split("/items/")[1].split("/versions/")
            version = version.split("/")[0]
            row = self.files[item.split("/")[0]]
            old = dict(row["versions"])[version]
            row["versions"].append((f"{len(row['versions']) + 1}.0", old))
            return {}
        if ":/" in path and path.endswith(":/content"):
            folder, name = path.split("/items/")[1].split(":/", 1)
            name = name[: -len(":/content")]
            if any(f["name"] == name for f in self.files.values()):
                from app.connectors.microsoft_word import WordRefused

                raise WordRefused("A file with that name already exists there. Nothing was changed.")
            item = f"NEW{len(self.files)}"
            self.files[item] = {"name": name, "versions": [("1.0", data)], "parent": folder}
            return {"id": item, "name": name}
        if method == "PUT" and path.endswith("/content"):
            if self.locked:
                raise WordLocked(LOCKED)
            row = self.files[path.split("/items/")[1].split("/")[0]]
            row["versions"].append((f"{len(row['versions']) + 1}.0", data))
            return {}
        raise AssertionError(f"unexpected call {method} {path}")


@pytest.fixture
def drive(monkeypatch):
    FakeDrive.reset()
    monkeypatch.setattr("app.tools.word.WordClient", FakeDrive)
    monkeypatch.setattr("app.core.word_changes.WordClient", FakeDrive)
    return FakeDrive


async def _turn(session, *calls, user_id="staff-1"):
    registry = Registry()
    word.register(registry)
    agent = agent_with(*TOOLS, max_steps=10)
    gemini = FakeGemini([*(call_response(name, args, f"w{i}") for i, (name, args) in enumerate(calls)), text_response("Done.")])
    settings = make_settings()
    result = await run_agent(
        session=session, agent=agent, settings=settings, registry=registry, gemini=gemini,
        agents={"office-assistant": agent}, conversation_id=None, customer_id="plant", user_id=user_id,
        message="Do it", task=None, context=None, trigger="chat",
    )
    return result, registry, agent, gemini, settings


async def _approve_all(session, result, registry, agent, gemini, settings):
    done = []
    for approval_id in result.pending_approvals:
        approval = await session.get(Approval, approval_id)
        done.append(await execute_approval(session, approval, decided_by="dana", registry=registry, settings=settings,
                                           gemini=gemini, agents={"office-assistant": agent}))
    return done


@pytest.mark.asyncio
async def test_create_from_template_waits_for_approval_and_fills(session, drive):
    args = {"folder_id": "b!me:FOLDER", "name": "Contract_Levi", "template_id": "b!me:01TEMPLATE", "values": {"client_name": "Levi", "fee": "900"}}
    result, registry, agent, gemini, settings = await _turn(session, ("word_create_document", args))
    assert len(result.pending_approvals) == 1 and len(drive.files) == 6  # nothing created before approval
    approval = await session.get(Approval, result.pending_approvals[0])
    assert "Contract_Levi" in approval.summary and "Levi" in approval.summary
    (done,) = await _approve_all(session, result, registry, agent, gemini, settings)
    assert done.status == "executed"
    created = next(f for f in drive.files.values() if f["name"] == "Contract_Levi.docx")
    text = _text(created["versions"][-1][1])
    assert "Dear Levi, the fee is 900." in text and "Client: Levi" in text and "{{" not in text
    assert "{{client_name}}" in _text(drive.files["01TEMPLATE"]["versions"][-1][1])  # the template is untouched
    change = (await session.scalars(select(ChangeRecord).where(ChangeRecord.tool == "word_create_document"))).one()
    assert change.reversible is False  # files are never deleted


@pytest.mark.asyncio
async def test_fill_placeholders_keeps_styles_and_reject_restores_the_old_version(session, drive):
    call = ("word_fill_placeholders", {"file_id": CONTRACT, "values": {"client_name": "Cohen", "fee": "1,200"}})
    result, registry, agent, gemini, settings = await _turn(session, call)
    assert len(drive.files["01CONTRACT"]["versions"]) == 1  # approval first
    await _approve_all(session, result, registry, agent, gemini, settings)
    versions = drive.files["01CONTRACT"]["versions"]
    assert [v for v, _ in versions] == ["1.0", "2.0"]
    document = open_document(versions[-1][1])
    first = document.paragraphs[0]
    assert first.text == "Dear Cohen, the fee is 1,200." and first.runs[0].bold is True
    assert "Client: Cohen" in _text(versions[-1][1])

    row = (await session.scalars(select(ChangeRecord).where(ChangeRecord.tool == "word_fill_placeholders"))).one()
    assert row.reversible and row.before["version"] == "1.0"
    assert summarize_change(row) == "Contract_Cohen.docx · filled 4 placeholders"
    outcome, _note = await revert_change(settings, None, row)
    assert outcome == "reverted"
    assert "{{client_name}}" in _text(drive.files["01CONTRACT"]["versions"][-1][1])  # the old content is current again
    assert len(drive.files["01CONTRACT"]["versions"]) == 3  # restoring adds a version, nothing is deleted


@pytest.mark.asyncio
async def test_revert_is_a_conflict_when_someone_saved_since(session, drive):
    call = ("word_replace_text", {"file_id": CONTRACT, "find": "Signed", "replace": "Agreed"})
    result, registry, agent, gemini, settings = await _turn(session, call)
    await _approve_all(session, result, registry, agent, gemini, settings)
    drive.files["01CONTRACT"]["versions"].append(("3.0", _docx()))  # another person saved
    row = (await session.scalars(select(ChangeRecord).where(ChangeRecord.tool == "word_replace_text"))).one()
    outcome, _ = await revert_change(settings, None, row)
    assert outcome == "conflict" and len(drive.files["01CONTRACT"]["versions"]) == 3


@pytest.mark.asyncio
async def test_what_cannot_run_is_refused_without_an_approval(session, drive):
    drive.files["01TEXT"] = {"name": "notes.txt", "versions": [("1.0", b"x")], "parent": "root"}
    calls = [
        ("word_append_paragraph", {"file_id": "b!me:01LOCKED", "text": "x"}),
        ("word_append_paragraph", {"file_id": "b!me:01HUGE", "text": "x"}),
        ("word_append_paragraph", {"file_id": "b!me:01SECRET", "text": "x"}),
        ("word_append_paragraph", {"file_id": "b!me:01TEXT", "text": "x"}),
        ("word_create_document", {"folder_id": "b!me:FOLDER", "name": "New", "template_id": "b!me:01SECRET"}),
        ("word_replace_text", {"file_id": CONTRACT, "find": "not there", "replace": "x"}),
    ]
    expected = ("locked", "larger", "password", "Only .docx", "password", "not in the document")
    for call, wanted in zip(calls, expected):
        result, _registry, _agent, gemini, _settings = await _turn(session, call)
        assert result.pending_approvals == [] and wanted in str(gemini.calls[-1]["contents"]), call
    assert not (await session.scalars(select(Approval))).all()
    assert len(drive.files) == 7 and all(len(row["versions"]) <= 1 for row in drive.files.values())


@pytest.mark.asyncio
async def test_a_file_outside_the_folder_limits_is_not_queued(session, drive, monkeypatch):
    monkeypatch.setattr("app.knowledge.onedrive.resolve_folders", lambda client, limits: set())
    monkeypatch.setattr("app.config.Settings.microsoft_folders", property(lambda self: {"Contracts": "x"}))
    result, _registry, _agent, gemini, _settings = await _turn(session, ("word_append_paragraph", {"file_id": CONTRACT, "text": "x"}))
    assert result.pending_approvals == [] and "outside the OneDrive folder limits" in str(gemini.calls[-1])


@pytest.mark.asyncio
async def test_a_save_that_finds_the_file_locked_fails_without_a_write(session, drive):
    result, registry, agent, gemini, settings = await _turn(session, ("word_append_paragraph", {"file_id": CONTRACT, "text": "More"}))
    drive.locked = True  # a save that Graph answers with 423
    (done,) = await _approve_all(session, result, registry, agent, gemini, settings)
    assert done.status == "failed" and "locked" in done.result["error"].lower()
    assert len(drive.files["01CONTRACT"]["versions"]) == 1


@pytest.mark.asyncio
async def test_append_and_visitors(session, drive):
    result, registry, agent, gemini, settings = await _turn(session, ("word_append_paragraph", {"file_id": CONTRACT, "text": "Thank you."}))
    await _approve_all(session, result, registry, agent, gemini, settings)
    assert _text(drive.files["01CONTRACT"]["versions"][-1][1]).count("Thank you.") == 1

    visitor = FakeGemini([text_response("Hello.")])
    registry = Registry()
    word.register(registry)
    await run_agent(
        session=session, agent=agent, settings=settings, registry=registry, gemini=visitor, agents={},
        conversation_id=None, customer_id="plant", user_id=None, message="Hi", task=None, context=None, trigger="chat",
    )
    assert not {spec.name for spec in visitor.calls[0]["declarations"]} & set(TOOLS)
