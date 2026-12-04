"""Catch a reply that says the team was told when nothing was passed to them."""

from __future__ import annotations

import re

_CLAIM = re.compile(
    r"(?:"
    r"\b(?:i|we)(?:['’]ve| have)?(?: just| now| already)? (?:passed|forwarded|sent|shared|escalated|transferred|submitted)\b"
    r"[^.!?\n]{0,80}\b(?:team|representative|staff|agent|colleague|someone)\b"
    r"|\b(?:i|we)(?:['’]ve| have)?(?: just| now| already)? (?:notified|informed|alerted) (?:the|our|a) (?:team|representative|staff)\b"
    r"|\byour (?:details|request|message|information|inquiry|enquiry)[^.!?\n]{0,30}\b(?:has|have|was|were) (?:been )?"
    r"(?:passed|forwarded|sent|shared|escalated|submitted)\b"
    r"|\b(?:someone|somebody|a representative|an agent|our team|the team|a member of (?:our|the) team|they|we)"
    r"(?: from (?:our|the) team)?(?: will|['’]ll) (?:\w+ )?(?:be in touch|be in contact|contact you|call you|reach out|get back to you|reply)\b"
    r"|העברתי[^.!?\n]{0,60}(?:לצוות|לנציג|הפרטים|פרטיך|הפנייה|הפניה|הבקשה)"
    r"|(?:הפרטים|פרטיך|הפנייה|הפניה|הבקשה)[^.!?\n]{0,30}(?:הועברו|הועברה|נשלחו|נשלחה)"
    r"|(?:נציג(?:ה)?|מישהו|הצוות|צוות)[^.!?\n]{0,40}(?:(?:י|ת)?יצרו?|(?:י|ת)חזרו?|(?:י|ת)יצור)[^.!?\n]{0,20}(?:קשר|אליך|אלייך|אליכם)"
    r"|(?:ניצור (?:איתך |איתכם |עמך )?קשר|נחזור (?:אליך|אלייך|אליכם))"
    r")",
    re.IGNORECASE,
)
# A question, an offer or a condition promises nothing yet.
_NOT_YET = re.compile(
    r"\?|\b(?:if|once|would you|do you want|shall i|can i|so that|in order to|after you|when you)\b"
    r"|(?<!\w)(?:אם|כדי|תרצה|תרצי|תרצו|לאחר ש|ברגע ש)",
    re.IGNORECASE,
)

NUDGE = (
    "Your reply says the request was passed to the team or that someone will contact the person, but no handoff "
    "happened. Call escalate_to_human now, with visitor_name and visitor_contact if they gave them. If something is "
    "missing, ask for it. Do not claim it was passed on unless the tool succeeds."
)
_HONEST_EN = (
    "Sorry, I haven't been able to pass your request to our team, so please don't wait for a call. "
    "Please contact us directly, or try again a little later."
)
_HONEST_HE = "מצטערים, לא הצלחנו להעביר את הפנייה לצוות, ולכן אין להמתין לשיחה. אנא פנו אלינו ישירות, או נסו שוב מאוחר יותר."


def claims_handoff(text: str) -> bool:
    sentences = re.split(r"(?<=[.!?\n])\s+", text or "")
    return any(_CLAIM.search(sentence) and not _NOT_YET.search(sentence) for sentence in sentences)


def honest_reply(text: str) -> str:
    """In the language of the reply it replaces."""
    return _HONEST_HE if re.search(r"[\u0590-\u05ff]", text or "") else _HONEST_EN
