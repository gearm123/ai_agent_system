"""Contact details reach the team, and a reply never claims a handoff that did not happen."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.handoff_claims import claims_handoff
from app.core.registry import Registry
from app.core.runner import run_agent
from app.db.models import Conversation, Message, Notification, User
from app.tools.handoff import escalate_to_human, register as register_handoff
from tests.conftest import make_settings
from tests.fakes import FakeGemini, call_response, text_response
from tests.test_runner import agent_with
from tests.test_widget_handoff import _chat, _ctx, run_queued_email

CLAIM = "I passed your details to our team, they'll contact you soon."


def test_claims_are_told_apart_from_offers():
    assert claims_handoff(CLAIM)
    assert claims_handoff("Thank you. A representative will contact you shortly.")
    assert claims_handoff("תודה, העברתי את הפרטים שלך לצוות.")
    assert claims_handoff("תודה, נציג ייצור איתך קשר בהקדם.")
    assert not claims_handoff("Would you like me to pass this on so someone will contact you?")
    assert not claims_handoff("If you share your phone number, our team will call you.")
    assert not claims_handoff("האם תרצה שאחבר אותך עם נציג?")
    assert not claims_handoff("We are open from nine to five.")


@pytest.mark.asyncio
async def test_team_handoff_stores_and_sends_the_contact_details(session):
    conversation = await _chat(session, mode="team")
    session.add(User(id="desk", customer_id="acme_test", name="Desk", role="support", allowed_agents=[]))
    await session.commit()
    await escalate_to_human(
        _ctx(session, conversation, make_settings()),
        reason="needs help", summary="Asked for help.", visitor_name="Noa", visitor_contact="050-0000000",
    )
    await session.refresh(conversation)
    assert (conversation.escalation_contact["name"], conversation.escalation_contact["contact"]) == ("Noa", "050-0000000")
    note = (await session.execute(select(Notification))).scalars().first()
    assert "Noa" in note.body and "050-0000000" in note.body


@pytest.mark.asyncio
async def test_hanging_smtp_never_loses_the_handoff(session, monkeypatch):
    timeouts: list[float] = []

    def hung(host, port, timeout):
        timeouts.append(timeout)
        raise TimeoutError("timed out")

    monkeypatch.setattr("app.connectors.imap_smtp.smtplib.SMTP", hung)
    conversation = await _chat(session, mode="notify")
    settings = make_settings(smtp_host="smtp.test", smtp_from="bot@acme.test")
    result = await escalate_to_human(
        _ctx(session, conversation, settings),
        reason="call back", summary="Wants a call.", visitor_name="Noa", visitor_contact="050-0000000",
    )
    assert result["status"] == "notified" and timeouts == []
    saved = {"name": "Noa", "contact": "050-0000000", "follow_up": True, "delivered": True}
    await session.refresh(conversation)
    assert conversation.escalation_contact == saved
    for _ in range(2):
        with pytest.raises(RuntimeError, match="retried"):
            await run_queued_email(session, settings)
    await run_queued_email(session, settings)
    assert timeouts == [15, 15, 15]
    await session.refresh(conversation)
    assert conversation.escalation_contact == {**saved, "delivered": False}
    assert (await session.execute(select(Notification.status))).scalar_one() == "failed"


async def _run(session, responses):
    registry = Registry()
    register_handoff(registry)
    gemini = FakeGemini(responses)
    result = await run_agent(
        session=session, agent=agent_with("escalate_to_human"), settings=make_settings(), registry=registry,
        gemini=gemini, agents={}, conversation_id=None, customer_id="plant", user_id=None,
        message="Noa, 050-0000000", task=None, context=None, trigger="chat",
    )
    shown = (await session.execute(select(Message).where(Message.role == "model", Message.type == "text"))).scalars()
    return result, gemini, [row.content["text"] for row in shown]


@pytest.mark.parents("plant")
@pytest.mark.asyncio
async def test_a_claimed_handoff_is_retried_with_the_tool(session):
    call = call_response("escalate_to_human", {"reason": "help", "summary": "Help.", "visitor_name": "Noa", "visitor_contact": "050-0000000"}, "c1")
    result, gemini, shown = await _run(session, [text_response(CLAIM), call])
    assert len(gemini.calls) == 2
    assert "escalate_to_human" in gemini.calls[1]["system_instruction"].split("no handoff happened")[1]
    assert result.status == "with_human" and CLAIM not in shown
    conversation = await session.get(Conversation, result.conversation_id)
    assert conversation.escalation_contact["contact"] == "050-0000000"


@pytest.mark.parents("plant")
@pytest.mark.asyncio
async def test_a_repeated_false_claim_is_replaced_with_an_honest_reply(session):
    result, gemini, shown = await _run(session, [text_response(CLAIM), text_response(CLAIM)])
    assert len(gemini.calls) == 2
    assert "haven't been able to pass" in result.reply
    assert shown == [result.reply]
