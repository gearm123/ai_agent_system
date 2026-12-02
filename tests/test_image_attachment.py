"""An attached image reaches the model as a note inside the user message."""

import base64

import pytest

from tests.fakes import FakeGemini, text_response
from tests.test_api import _company, _key


@pytest.mark.asyncio
async def test_message_with_an_image_attachment_contains_the_image_note(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await _company(client, admin, "plant", ["office-assistant"])
    dana = await _key(client, "plant", "dana")
    application.state.gemini = FakeGemini([text_response("I can't read images yet.")])
    name = "Screenshot 2026-07-19 151537.png"
    response = await client.post(
        "/agents/office-assistant/chat",
        headers=dana,
        json={
            "customer_id": "plant",
            "user_id": "dana",
            "message": "What's in this image?",
            "documents": [{"name": name, "mime_type": "image/png", "data_base64": base64.b64encode(b"\x89PNG\x00").decode()}],
        },
    )
    assert response.status_code == 200
    call = application.state.gemini.calls[0]
    sent = [part.text or "" for part in call["contents"][-1].parts]
    assert any("What's in this image?" in text for text in sent)
    assert any(f"[Image {name} attached; image contents are not read yet]" in text for text in sent)
    assert "never search other sources for an attached file by its name" in call["system_instruction"]
