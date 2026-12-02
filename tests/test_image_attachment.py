"""An attached image reaches the model inline in its turn, and as a note afterwards."""

import base64

import pytest

from tests.fakes import FakeGemini, text_response
from tests.test_api import _company, _key


@pytest.mark.asyncio
async def test_message_with_an_image_attachment_sends_the_image_inline(api):
    client, application = api
    admin = {"X-API-Key": "test-key"}
    await _company(client, admin, "plant", ["office-assistant"])
    dana = await _key(client, "plant", "dana")
    application.state.gemini = FakeGemini([text_response("A screenshot."), text_response("Yes.")])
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
    [image] = [part.inline_data for part in call["contents"][-1].parts if part.inline_data]
    assert (image.mime_type, image.data) == ("image/png", b"\x89PNG\x00")
    assert "never search other sources for an attached file by its name" in call["system_instruction"]

    response = await client.post(
        "/agents/office-assistant/chat",
        headers=dana,
        json={
            "customer_id": "plant",
            "user_id": "dana",
            "message": "Anything else?",
            "conversation_id": response.json()["conversation_id"],
        },
    )
    assert response.status_code == 200
    parts = [part for content in application.state.gemini.calls[1]["contents"] for part in content.parts]
    assert not any(part.inline_data for part in parts)
    assert any(f"[Image {name} was attached earlier]" in (part.text or "") for part in parts)
