"""Shared drives are listed, searched and read like My Drive."""

from __future__ import annotations

import pytest

from app.connectors.google_drive import GoogleDriveClient
from app.knowledge.sync import _drive_plan, _load_drive_file
from tests.conftest import make_settings

DOC = "application/vnd.google-apps.document"
FOLDER = "application/vnd.google-apps.folder"


class _Request:
    def __init__(self, result):
        self.result = result

    def execute(self):
        return self.result


class FakeDriveApi:
    """Behaves like Drive: shared-drive items show only when all three list options are sent."""

    def __init__(self, incomplete: bool = False):
        self.incomplete = incomplete
        self.exported: list[str] = []
        self.rows = [
            {"id": "mine", "name": "mine.txt", "mimeType": "text/plain", "parents": ["my-folder"]},
            {"id": "team", "name": "team plan", "mimeType": DOC, "parents": ["team-folder"], "driveId": "d1"},
            {"id": "team-folder", "name": "Team", "mimeType": FOLDER, "parents": ["d1"], "driveId": "d1"},
        ]

    def files(self):
        return self

    def list(self, **kwargs):
        shared = (
            kwargs.get("corpora") == "allDrives"
            and kwargs.get("supportsAllDrives")
            and kwargs.get("includeItemsFromAllDrives")
        )
        query = kwargs["q"]
        found = []
        for row in self.rows:
            if row.get("driveId") and not shared:
                continue
            if "in parents" in query and f"'{row['parents'][0]}' in parents" not in query:
                continue
            if f"mimeType != '{FOLDER}'" in query and row["mimeType"] == FOLDER:
                continue
            if f"mimeType = '{FOLDER}'" in query and row["mimeType"] != FOLDER:
                continue
            found.append({**row, "modifiedTime": "2026-03-01T00:00:00Z"})
        return _Request({"files": found, "incompleteSearch": self.incomplete})

    def export_media(self, fileId, mimeType):  # the real export takes no supportsAllDrives
        self.exported.append(fileId)
        return fileId


class FakeDownloader:
    def __init__(self, buffer, request, chunksize):
        self.buffer = buffer

    def next_chunk(self):
        self.buffer.write(b"shared text")
        return None, True


@pytest.fixture
def api(monkeypatch):
    fake = FakeDriveApi()
    monkeypatch.setattr(GoogleDriveClient, "_api", lambda self: fake)
    monkeypatch.setattr(GoogleDriveClient, "configured", lambda self: True)
    monkeypatch.setattr("googleapiclient.http.MediaIoBaseDownload", FakeDownloader)
    return fake


def test_a_shared_drive_file_is_synced_searched_and_read(api):
    settings = make_settings(drive_folders_json="{}")
    plan, truncated = _drive_plan(settings)
    entries = {entry["meta"]["id"]: entry for entry in plan}
    assert set(entries) == {"mine", "team"} and not truncated
    assert entries["team"]["folder"] == "Team"

    client = GoogleDriveClient(settings)
    found = client.search("plan", folder_ids=[], mime_type=None, modified_after=None, max_results=10)
    assert "team" in {row["id"] for row in found}

    loaded = _load_drive_file(settings, "Team", entries["team"]["meta"])
    assert loaded["text"] == "shared text"
    assert api.exported == ["team"]


@pytest.mark.parametrize("folder_id, file_id", [("team-folder", "team"), ("my-folder", "mine")])
def test_a_chosen_folder_works_in_either_kind_of_drive(api, folder_id, file_id):
    settings = make_settings(drive_folders_json=f'{{"Chosen": "{folder_id}"}}')
    plan, truncated = _drive_plan(settings)
    assert [entry["meta"]["id"] for entry in plan] == [file_id]
    assert not truncated


def test_an_incomplete_search_removes_nothing(api):
    api.incomplete = True
    _plan, truncated = _drive_plan(make_settings(drive_folders_json="{}"))
    assert truncated
