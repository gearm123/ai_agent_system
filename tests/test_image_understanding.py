"""An attached image is sent inline in its own turn and replaced by a note afterwards."""

import base64

import pytest

from app.tools.input_documents import IMAGE_MAX_BYTES, prepare_documents
from tests.fakes import FakeGemini, text_response
from tests.test_api import _company, _key

PNG = b"\x89PNG\r\n\x1a\n\x00"


def _document(name: str, raw: bytes = PNG) -> dict:
    return {"name": name, "mime_type": "image/png", "data_base64": base64.b64encode(raw).decode()}


@pytest.mark.asyncio
async def test_image_is_inline_in_the_current_turn_and_a_note_in_history(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await _company(client, admin, "plant", ["office-assistant"])
    dana = await _key(client, "plant", "dana")
    application.state.gemini = FakeGemini([text_response("A photo."), text_response("Yes.")])
    body = {"customer_id": "plant", "user_id": "dana", "message": "What is in this image?", "documents": [_document("photo.png")]}
    first = await client.post("/agents/office-assistant/chat", headers=dana, json=body)
    assert first.status_code == 200
    current = application.state.gemini.calls[0]["contents"][-1].parts
    assert [part.inline_data.data for part in current if part.inline_data] == [PNG]
    assert not any("was attached earlier" in (part.text or "") for part in current)

    follow_up = {"customer_id": "plant", "user_id": "dana", "message": "Sure?", "conversation_id": first.json()["conversation_id"]}
    assert (await client.post("/agents/office-assistant/chat", headers=dana, json=follow_up)).status_code == 200
    parts = [part for content in application.state.gemini.calls[1]["contents"] for part in content.parts]
    assert not any(part.inline_data for part in parts)
    assert any("[Image photo.png was attached earlier]" in (part.text or "") for part in parts)


def test_images_over_the_limits_get_a_reason():
    images: dict = {}
    documents = [_document("big.png", b"x" * (IMAGE_MAX_BYTES + 1))] + [_document(f"{n}.png") for n in range(6)]
    results = prepare_documents(documents, max_chars=15_000, images=images)
    assert len(images) == 5
    assert results[0]["text"] == "[Image big.png attached but not read: it is over the 7 MB limit]"
    assert results[-1]["text"] == "[Image 5.png attached but not read: only 5 images per message are read]"
