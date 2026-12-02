"""Attachments say when they were cut, could not be read, or are images."""

import base64

from app.tools.input_documents import prepare_documents


def _data(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def test_cut_files_end_with_a_partial_marker_and_share_the_limit():
    first, second = prepare_documents(
        [{"name": "a.txt", "text": "a" * 50_000}, {"name": "b.txt", "text": "b" * 40_000}], max_chars=15_000
    )
    assert first["text"] == "a" * 50_000
    assert second["text"] == "b" * 30_000 + "\n[PARTIAL: only the first 30000 of 40000 characters of b.txt were included]"


def test_unreadable_files_get_a_note():
    results = prepare_documents(
        [
            {"name": "app.exe", "mime_type": "application/octet-stream", "data_base64": _data(b"MZ\x00\x01")},
            {"name": "bad.docx", "data_base64": _data(b"not a zip")},
            {"name": "empty.txt", "data_base64": _data(b"   ")},
        ],
        max_chars=15_000,
    )
    assert [item["text"] for item in results] == [
        "[Could not read app.exe: unsupported file type]",
        "[Could not read bad.docx: the file is corrupt or invalid]",
        "[Could not read empty.txt: no text extracted]",
    ]


def test_images_get_a_note():
    [image] = prepare_documents(
        [{"name": "photo.png", "mime_type": "image/png", "data_base64": _data(b"\x89PNG\x00")}], max_chars=15_000
    )
    assert image["text"] == "[Image photo.png attached; image contents are not read yet]"
