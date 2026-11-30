"""Email bodies drop images, markup, tracking links, and old quoted messages."""

from app.connectors.mail_text import clean_email_body, present_email_text


def test_markup_images_and_tracking_urls_are_removed():
    raw = (
        "<p>Hello <b>Gil</b></p>"
        '<img src="data:image/gif;base64,AAAA">'
        "<a href=\"https://urldefense.proofpoint.com/v2/url?u=http\">x</a>"
        " See https://example.com/report"
        " and https://www.comsign.co.il/verificationHTML/VerifyPDF.html?utm_source=mail_signature"
    )
    text, length = clean_email_body(raw)
    assert "Hello" in text and "Gil" in text
    assert "<p>" not in text and "data:image" not in text
    assert "urldefense" not in text and "utm_source" not in text
    assert "https://example.com/report" in text
    assert length == len(text)


def test_quoted_history_keeps_the_latest_three_messages():
    raw = "\n\n".join(
        [
            "Newest note.",
            "On Mon, 1 Jun 2026, Ada wrote:\nSecond note.",
            "On Sun, 31 May 2026, Bo wrote:\nThird note.",
            "On Sat, 30 May 2026, Cy wrote:\nFourth note.",
        ]
    )
    text, length = clean_email_body(raw)
    assert "Newest note." in text
    assert "Second note." in text
    assert "Third note." in text
    assert "Fourth note." not in text
    assert length == len(text)


def test_an_image_attachment_is_left_out_of_the_text():
    text, length = present_email_text(
        "Hello\n\nAttachment: image001.gif\nGIF89a binary",
        [("notes.txt", "A short note."), ("logo.png", "GIF89a")],
    )
    assert "Hello" in text
    assert "A short note." in text
    assert "GIF89a" not in text
    assert "logo.png" not in text
    assert length == len(text)
