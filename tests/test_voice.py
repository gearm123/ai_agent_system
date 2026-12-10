"""Phone calls on a company's Twilio number, against a fake Twilio media stream and a fake Live session."""

from __future__ import annotations

import asyncio
import audioop
import base64
import json
import math
import re
import struct
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from urllib.parse import urlencode

import pytest
from fastapi import WebSocketDisconnect
from sqlalchemy import select, update

from app.api import voice
from app.channels import twilio, voice_audio, voice_call, voice_transfer
from app.core.registry import ToolSpec
from app.core.runner import VISITOR_BLOCKED_TOOLS
from app.db.models import (
    AgentRun, Approval, Contact, Conversation, Customer, CustomerSource, GeminiCall, Message, Notification,
    SmsOptOut, ToolCallRecord, User, VoiceCall, WebhookDelivery, WebhookEndpoint, Widget, utcnow,
)
from app.db.repositories import add_message, save_customer, sync_agents
from app.knowledge.index import replace_item_chunks
from app.staff.sessions import open_staff_session
from tests.fakes import bag_vector

SID = "AC" + "a1" * 16
TOKEN = "SECRET-twilio-auth-token"
ADMIN = {"X-API-Key": "test-key"}
AGENT = "website-assistant"
NUMBER = "+97230000000"
CALLER = "+972501234567"
FACT = "We are open Sunday to Thursday, nine to five."


def _pcm(samples: int) -> bytes:
    return b"\x00\x10" * samples


def _message(**content) -> NS:
    fields = {"input_transcription": None, "output_transcription": None, "model_turn": None, "interrupted": None, "turn_complete": None}
    return NS(server_content=NS(**{**fields, **content}), tool_call=None, usage_metadata=None, go_away=None)


def _said(text: str) -> NS:
    audio = NS(inline_data=NS(data=_pcm(2400), mime_type="audio/pcm;rate=24000"))
    return _message(output_transcription=NS(text=text), model_turn=NS(parts=[audio]))


def _heard(text: str) -> NS:
    return _message(input_transcription=NS(text=text))


def _done() -> NS:
    return _message(turn_complete=True)


def _count(modality: str, tokens: int) -> NS:
    return NS(modality=NS(value=modality), token_count=tokens)


def _usage() -> NS:
    usage = NS(
        prompt_token_count=1000, response_token_count=500, thoughts_token_count=100, cached_content_token_count=None,
        tool_use_prompt_token_count=None, prompt_tokens_details=[_count("TEXT", 400), _count("AUDIO", 600)],
        response_tokens_details=[_count("AUDIO", 500)],
    )
    return NS(server_content=None, tool_call=None, usage_metadata=usage, go_away=None)


def _tool(query: str) -> NS:
    return _call("search_knowledge_website", source="website", query=query)


def _call(tool: str, /, **args) -> NS:
    call = NS(id="c1", name=tool, args=args)
    return NS(server_content=None, tool_call=NS(function_calls=[call]), usage_metadata=None, go_away=None)


class FakeLive:
    """The Gemini client: embeds text, and plays a scripted session."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue()
        self.model = self.config = None
        self.greetings: list = []
        self.audio: list = []
        self.texts: list[str] = []
        self.tool_responses: list = []
        self.on_greeting: list = []
        self.on_text: list = []

    async def embed(self, text, task_type=None):
        return bag_vector(text)

    @asynccontextmanager
    async def live(self, model, config):
        self.model, self.config = model, config
        yield self

    def push(self, *messages) -> None:
        for message in messages:
            self.queue.put_nowait(message)

    async def send_client_content(self, *, turns, turn_complete):
        self.greetings.append(turns.parts[0].text)
        self.push(*self.on_greeting)

    async def send_realtime_input(self, *, audio=None, text=None):
        if audio is not None:
            self.audio.append(audio)
        else:
            self.texts.append(text)
            self.push(*self.on_text)

    async def send_tool_response(self, *, function_responses):
        self.tool_responses.extend(function_responses)
        passages = function_responses[0].response.get("passages") or []
        # The spoken answer is made from what the tool returned.
        answer = "We open at nine." if "nine to five" in str(passages) else "Done."
        self.push(_said(answer), _usage(), _done())

    async def receive(self):
        while True:
            message = await self.queue.get()
            yield message
            if message.server_content is not None and message.server_content.turn_complete:
                return


class FakeStream:
    """Twilio's side of the media stream."""

    def __init__(self, app) -> None:
        self.app = app
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []
        self.closed: int | None = None

    def push(self, event: str, **fields) -> None:
        self.incoming.put_nowait({"event": event, **fields})

    def start(self, token: str, call_sid: str = "CA1") -> None:
        self.push("connected")
        self.push("start", start={"streamSid": "MZ1", "callSid": call_sid, "customParameters": {"token": token}})

    def hang_up(self) -> None:
        self.incoming.put_nowait(None)

    async def accept(self) -> None:
        pass

    async def receive_text(self) -> str:
        message = await self.incoming.get()
        if message is None:
            raise WebSocketDisconnect(1000)
        return json.dumps(message)

    async def send_text(self, text: str) -> None:
        message = json.loads(text)
        self.sent.append(message)
        if message["event"] == "mark":
            self.push("mark", mark=message["mark"])

    async def close(self, code: int = 1000) -> None:
        self.closed = code

    def events(self) -> list[str]:
        return [item["event"] for item in self.sent]


@pytest.fixture
def fake_twilio(monkeypatch):
    async def call(account_sid, token, method, path, data=None):
        return {"incoming_phone_numbers": [{"phone_number": data["PhoneNumber"], "capabilities": {"sms": True}}]}

    monkeypatch.setattr(twilio, "call", call)


@pytest.fixture
async def setup(api, fake_twilio):
    client, application = api
    factory = application.state.session_factory
    async with factory() as session:
        await sync_agents(session)
        await save_customer(session, customer_id="acme_test", name="Acme", agents=[AGENT], sources=[])
        session.add(User(id="dana", customer_id="acme_test", name="Dana", role="admin", allowed_agents=[]))
        session.add(Widget(id="w1", company_id="acme_test", public_key="pk1", agent_name=AGENT))
        session.add(CustomerSource(customer_id="acme_test", source="website"))
        await session.commit()
        # Stored as the indexer stores it: Postgres searches a vector column that a bare row would leave empty.
        await replace_item_chunks(
            session, customer_id="acme_test", source="website", item_id="p1", item_name="Hours", folder=None,
            owner_id=None, pieces=[(FACT, bag_vector(FACT))],
        )
    body = {"account_sid": SID, "auth_token": TOKEN, "phone_number": NUMBER, "widget_id": "w1"}
    assert (await client.put("/twilio/acme_test", json=body, headers=ADMIN)).status_code == 200
    saved = await client.put(
        "/twilio/acme_test/voice",
        json={"enabled": True, "greeting": "Welcome to Acme", "language": "he", "voice": "Puck"}, headers=ADMIN,
    )
    assert saved.status_code == 200, saved.text
    application.state.settings.gemini_api_key = "test"
    gemini = application.state.gemini = FakeLive()
    return NS(client=client, app=application, factory=factory, gemini=gemini)


async def _ring(setup, *, token: str = TOKEN, to: str = NUMBER, call_sid: str = "CA1", caller: str = CALLER):
    params = {"CallSid": call_sid, "From": caller, "To": to}
    url = setup.app.state.settings.public_base_url.rstrip("/") + voice.WEBHOOK_PATH
    headers = {"X-Twilio-Signature": twilio.signature(token, url, params), "Content-Type": "application/x-www-form-urlencoded"}
    return await setup.client.post(voice.WEBHOOK_PATH, content=urlencode(params), headers=headers)


def _stream_token(twiml: str) -> str:
    return re.search(r'name="token" value="([^"]+)"', twiml)[1]


async def _connect(setup, caller: str = CALLER) -> tuple[FakeStream, asyncio.Task]:
    answered = await _ring(setup, caller=caller)
    stream = FakeStream(setup.app)
    stream.start(_stream_token(answered.text))
    return stream, asyncio.create_task(voice.media_stream(stream))


async def _until(condition) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


async def _all(factory, model) -> list:
    async with factory() as session:
        return list((await session.execute(select(model))).scalars().all())


async def test_webhook_checks_the_signature_and_routes_by_number(setup):
    assert (await _ring(setup, token="wrong")).status_code == 403
    assert "<Reject/>" in (await _ring(setup, to="+972399999999")).text
    answered = await _ring(setup)
    assert answered.headers["content-type"].startswith("text/xml")
    assert '<Connect><Stream url="ws://127.0.0.1:8000/public/twilio/voice/stream">' in answered.text
    assert voice.STREAM_PATH in {getattr(route, "path", "") for route in setup.app.routes} | {
        route.path for route in voice.webhook_router.routes
    }
    off = {"enabled": False, "greeting": "", "language": "en", "voice": "Kore"}
    assert (await setup.client.put("/twilio/acme_test/voice", json=off, headers=ADMIN)).status_code == 200
    assert "<Reject/>" in (await _ring(setup)).text


async def test_settings(setup):
    shown = (await setup.client.get("/twilio/acme_test/voice", headers=ADMIN)).json()
    assert (shown["enabled"], shown["greeting"], shown["language"], shown["voice"]) == (True, "Welcome to Acme", "he", "Puck")
    assert shown["webhook_url"].endswith("/public/twilio/voice") and "Kore" in shown["voices"]
    bad = {"enabled": True, "greeting": "", "language": "en", "voice": "Nobody"}
    assert (await setup.client.put("/twilio/acme_test/voice", json=bad, headers=ADMIN)).status_code == 400
    # SMS keeps its own address and fields.
    sms = (await setup.client.get("/twilio/acme_test", headers=ADMIN)).json()
    assert sms["webhook_url"].endswith("/public/twilio/sms") and "enabled" not in sms
    assert (await setup.client.delete("/twilio/acme_test", headers=ADMIN)).status_code == 200


async def test_token_works_once_for_its_own_call(setup):
    token = _stream_token((await _ring(setup)).text)
    async with setup.factory() as session:
        assert await voice.claim_token(session, token, "CA-other") is None
        assert await voice.claim_token(session, "made-up", "CA1") is None
        claimed = await voice.claim_token(session, token, "CA1")
        assert claimed and claimed[1] == CALLER
        assert await voice.claim_token(session, token, "CA1") is None
    stream = FakeStream(setup.app)
    stream.start(token)
    await voice.media_stream(stream)
    assert stream.closed == 1008 and setup.gemini.config is None


async def test_expired_token_is_refused(setup):
    token = _stream_token((await _ring(setup)).text)
    async with setup.factory() as session:
        await session.execute(update(VoiceCall).values(expires_at=utcnow() - timedelta(seconds=1)))
        await session.commit()
        assert await voice.claim_token(session, token, "CA1") is None


async def test_audio_round_trip():
    tone = struct.pack("<800h", *(int(8000 * math.sin(2 * math.pi * 300 * n / 8000)) for n in range(800)))
    phone = audioop.lin2ulaw(tone, 2)
    model = voice_audio.FromPhone()(phone)
    assert abs(len(model) - 2 * len(tone)) <= 4  # 16 kHz
    at_24k = audioop.ratecv(model, 2, 1, 16000, 24000, None)[0]
    down = voice_audio.ToPhone()
    back = down(at_24k[:1001]) + down(at_24k[1001:])  # a chunk may split a sample
    assert abs(len(back) - len(phone)) <= 4
    again = audioop.ulaw2lin(back, 2)
    length = min(len(again), len(tone))
    difference = audioop.add(again[:length], audioop.mul(tone[:length], 2, -1), 2)
    assert audioop.rms(difference, 2) < 0.15 * audioop.rms(tone, 2)


async def test_a_call_is_a_transcript_with_knowledge_barge_in_and_cost(setup):
    setup.gemini.on_greeting = [_said("Welcome to Acme"), _done()]
    stream, task = await _connect(setup)
    await _until(lambda: "media" in stream.events())
    stream.push("media", media={"payload": base64.b64encode(b"\xff" * 160).decode()})
    await _until(lambda: setup.gemini.audio)
    setup.gemini.push(_heard("When are you open?"), _tool("open Sunday to Thursday"))
    await _until(lambda: "We open at nine." in str(stream.sent) or stream.events().count("media") == 2)
    setup.gemini.push(_said("Anything else"), _message(interrupted=True), _done())
    await _until(lambda: "clear" in stream.events())
    await asyncio.sleep(0.1)
    stream.push("stop")
    await asyncio.wait_for(task, 5)

    gemini = setup.gemini
    assert gemini.model == "gemini-4-live" and gemini.audio[0].mime_type == "audio/pcm;rate=16000"
    assert "Welcome to Acme" in gemini.greetings[0]
    assert "Speak Hebrew." in gemini.config.system_instruction
    assert gemini.config.speech_config.language_code == "he-IL"
    names = [item.name for item in gemini.config.tools[0].function_declarations]
    assert {"search_knowledge_website", "search_items_website", "capture_lead", "send_follow_up_text"} <= set(names)
    assert FACT in str(gemini.tool_responses[0].response)
    assert {item["streamSid"] for item in stream.sent} == {"MZ1"}

    [conversation] = await _all(setup.factory, Conversation)
    assert (conversation.channel, conversation.channel_address, conversation.user_id) == ("voice", CALLER, None)
    assert [row.phone for row in await _all(setup.factory, Contact) if row.id == conversation.contact_id] == [CALLER]
    lines = sorted(await _all(setup.factory, Message), key=lambda row: row.seq)
    assert [(row.role, row.content["text"]) for row in lines] == [
        ("model", "Welcome to Acme"), ("user", "When are you open?"), ("user", "looked up company information"),
        ("model", "We open at nine."), ("model", "Anything else"),
    ]
    [record] = await _all(setup.factory, GeminiCall)
    assert (record.input_tokens, record.output_tokens, record.thinking_tokens) == (1000, 500, 100)
    assert record.cost == pytest.approx((400 * 0.75 + 600 * 3.00 + 100 * 4.50 + 500 * 12.00) / 1_000_000)
    [run] = await _all(setup.factory, AgentRun)
    assert run.status == "completed" and run.cost == pytest.approx(record.cost)
    assert [row.name for row in await _all(setup.factory, ToolCallRecord)] == ["search_knowledge_website"]

    # Support staff find it under calls and can read it.
    async with setup.factory() as session:
        session.add(User(id="sam", customer_id="acme_test", name="Sam", role="support", allowed_agents=[]))
        await session.commit()
        staff = {"X-Staff-Session": await open_staff_session(session, user_id="sam", customer_id="acme_test", platform_admin=False)}
    listed = (await setup.client.get("/inbox/calls", headers=staff)).json()
    assert [item["title"] for item in listed] == [CALLER]
    opened = (await setup.client.get(f"/conversations/{conversation.id}", headers=staff)).json()
    assert opened["channel"] == "voice" and len(opened["messages"]) == 5
    assert (await setup.client.get("/inbox", headers=staff)).json() == []


async def test_the_call_ends_politely_at_the_longest_length(setup):
    setup.app.state.settings.voice_max_minutes = 0.002
    setup.gemini.on_text = [_said("I have to go now, goodbye."), _done()]
    stream, task = await _connect(setup)
    await asyncio.wait_for(task, 5)
    assert setup.gemini.texts == [voice_call.GOODBYE]
    assert stream.events() == ["media", "mark"] and stream.closed == 1000


async def test_a_caller_who_hangs_up_ends_the_call(setup):
    stream, task = await _connect(setup)
    stream.hang_up()
    await asyncio.wait_for(task, 5)
    [run] = await _all(setup.factory, AgentRun)
    assert run.status == "completed" and await _all(setup.factory, GeminiCall) == []


async def test_usage_limit_says_so_and_hangs_up(setup, monkeypatch):
    async def full(*_args):
        return True

    monkeypatch.setattr("app.core.usage_limit.blocked", full)
    answered = await _ring(setup)
    assert '<Say language="he-IL"' in answered.text and "<Hangup/>" in answered.text and "<Stream" not in answered.text
    assert await _all(setup.factory, VoiceCall) == [] and await _all(setup.factory, Conversation) == []


async def _use(setup, *calls: NS, caller: str = CALLER) -> list[dict]:
    """One phone call that runs these tool calls and returns what the model was told."""
    stream, task = await _connect(setup, caller)
    await _until(lambda: setup.gemini.greetings)
    for number, call in enumerate(calls, 1):
        setup.gemini.push(call)
        await _until(lambda: len(setup.gemini.tool_responses) >= number)
    stream.push("stop")
    await asyncio.wait_for(task, 5)
    return [item.response for item in setup.gemini.tool_responses]


def _offered(setup) -> set[str]:
    return {item.name for item in setup.gemini.config.tools[0].function_declarations}


async def _lines(setup) -> list[str]:
    rows = sorted(await _all(setup.factory, Message), key=lambda row: row.seq)
    return [row.content["text"] for row in rows if row.type == "event"]


LEAD = {"name": "Noa", "interest": "valves", "summary": "Wants a quote."}


async def test_only_the_widget_agents_tools_are_offered(setup):
    agents = setup.app.state.agents
    agents[AGENT] = replace(agents[AGENT], tools=[name for name in agents[AGENT].tools if name != "capture_lead"])
    [answer] = await _use(setup, _call("capture_lead", consent=True, **LEAD))
    assert "capture_lead" not in _offered(setup) and "not available" in answer["error"]
    assert not _offered(setup) & (VISITOR_BLOCKED_TOOLS | {"search_knowledge_gmail"})
    assert [row for row in await _all(setup.factory, Contact) if row.lead_at] == []


async def test_a_lead_needs_consent_takes_the_callers_number_and_is_marked(setup):
    refused, saved = await _use(
        setup, _call("capture_lead", consent=False, **LEAD), _call("capture_lead", consent=True, **LEAD)
    )
    assert "not agreed" in refused["error"] and saved["status"] == "saved"
    [contact] = [row for row in await _all(setup.factory, Contact) if row.lead_at]
    assert (contact.phone, contact.lead_summary) == (CALLER, "Captured by voice, verify. Wants a quote.")
    lines = await _lines(setup)
    assert lines[0] == "tried, did not work: saved contact details (captured by voice, verify)"
    assert "saved contact details (captured by voice, verify)" in lines
    assert "spell" in setup.gemini.config.system_instruction


async def test_a_withheld_number_is_not_used(setup):
    [answer] = await _use(setup, _call("capture_lead", consent=True, **LEAD), caller="+266696687")
    assert "phone number" in answer["error"] and "send_follow_up_text" not in _offered(setup)


@pytest.fixture
def slow_tool(setup, monkeypatch):
    """A side tool of the widget agent that takes as long as the test says."""
    state = NS(seconds=0.2)

    async def check_stock(ctx):
        await asyncio.sleep(state.seconds)
        return {"stock": 7}

    registry = setup.app.state.registry
    registry.register(ToolSpec(
        name="check_stock", description="Stock.", parameters={"type": "object", "properties": {}},
        implementation=check_stock,
    ))
    agents = setup.app.state.agents
    agents[AGENT] = replace(agents[AGENT], tools=[*agents[AGENT].tools, "check_stock"])
    monkeypatch.setattr(voice_call, "FILLER_AFTER", 0.05)
    return state


async def test_a_slow_tool_gets_one_filler(setup, slow_tool):
    [answer] = await _use(setup, _call("check_stock"))
    assert answer["stock"] == 7
    assert len(setup.gemini.texts) == 1 and "one moment, checking" in setup.gemini.texts[0]


async def test_a_tool_that_takes_too_long_is_given_up(setup, slow_tool, monkeypatch):
    slow_tool.seconds = 30
    monkeypatch.setattr(voice_call, "TOOL_TIMEOUT", 0.2)
    [answer] = await _use(setup, _call("check_stock"))
    assert answer == voice_call.TIMED_OUT
    assert await _lines(setup) == ["tried, did not work: check stock"]


async def test_a_write_waits_for_approval_without_holding_the_call(setup):
    done = []

    async def book(ctx, day: str):
        done.append(day)
        return {"ok": True}

    setup.app.state.registry.register(ToolSpec(
        name="book_visit", description="Book.", side_effect=True, implementation=book,
        parameters={"type": "object", "properties": {"day": {"type": "string"}}, "required": ["day"]},
    ))
    agents = setup.app.state.agents
    agents[AGENT] = replace(agents[AGENT], tools=[*agents[AGENT].tools, "book_visit"])
    [answer] = await _use(setup, _call("book_visit", day="Monday"))
    assert answer["status"] == "pending_approval" and "team will confirm" in answer["note"] and done == []
    [approval] = await _all(setup.factory, Approval)
    assert (approval.action, approval.id) == ("book_visit", answer["approval_id"])
    assert "waiting for approval: book visit" in await _lines(setup)


async def test_a_follow_up_text_needs_a_yes_and_respects_opt_out(setup, monkeypatch):
    sent = []

    async def call(account_sid, token, method, path, data=None):
        sent.append(data)
        return {"sid": "SM1"}

    monkeypatch.setattr(twilio, "call", call)
    text = {"message": "Open nine to five.", "to": "+972599999999"}
    refused, done = await _use(
        setup, _call("send_follow_up_text", caller_said_yes=False, **text),
        _call("send_follow_up_text", caller_said_yes=True, **text),
    )
    assert "error" in refused and done == {"sent": True}
    assert [(item["To"], item["From"]) for item in sent] == [(CALLER, NUMBER)]

    async with setup.factory() as session:
        session.add(SmsOptOut(company_id="acme_test", phone=CALLER))
        await session.commit()
    setup.gemini.tool_responses.clear()
    setup.gemini.greetings.clear()
    [answer] = await _use(setup, _call("send_follow_up_text", caller_said_yes=True, **text))
    assert "error" in answer and "send_follow_up_text" not in _offered(setup) and len(sent) == 1


STAFF = ["+972521111111", "+972522222222"]
ALWAYS = {"days": [0, 1, 2, 3, 4, 5, 6], "from": "00:00", "to": "00:00", "timezone": "Asia/Jerusalem"}


@pytest.fixture
def calls_api(setup, monkeypatch):
    """The fake Calls API: what the live call was redirected to."""
    redirected: list[tuple[str, str]] = []

    async def call(account_sid, token, method, path, data=None):
        redirected.append((path, data["Twiml"]))
        return {"sid": "CA1"}

    monkeypatch.setattr(twilio, "call", call)
    return redirected


async def _transfer_settings(setup, numbers=STAFF, hours=ALWAYS):
    body = {
        "enabled": True, "greeting": "", "language": "en", "voice": "Kore",
        "transfer_numbers": numbers, "hours": hours, "ring_seconds": 15,
    }
    return await setup.client.put("/twilio/acme_test/voice", json=body, headers=ADMIN)


async def _post(setup, url: str, *, token: str = TOKEN, **params):
    """A signed Twilio callback to an address taken from TwiML."""
    headers = {"X-Twilio-Signature": twilio.signature(token, url, params), "Content-Type": "application/x-www-form-urlencoded"}
    base = setup.app.state.settings.public_base_url.rstrip("/")
    return await setup.client.post(url.removeprefix(base), content=urlencode(params), headers=headers)


def _address(twiml: str, name: str) -> str:
    return re.search(rf'{name}="([^"]+)"', twiml)[1].replace("&amp;", "&")


async def _escalate(setup) -> tuple[dict, asyncio.Task, FakeStream]:
    stream, task = await _connect(setup)
    await _until(lambda: setup.gemini.greetings)
    setup.gemini.push(_call("escalate_to_human", summary="Broken valve"))
    await _until(lambda: setup.gemini.tool_responses)
    return setup.gemini.tool_responses[0].response, task, stream


async def test_transfer_settings(setup):
    shown = (await setup.client.get("/twilio/acme_test/voice", headers=ADMIN)).json()
    assert (shown["transfer_numbers"], shown["ring_seconds"], shown["hours"]["timezone"]) == ([], 20, "Asia/Jerusalem")
    assert (await _transfer_settings(setup, ["0521111111"])).status_code == 400
    assert (await _transfer_settings(setup, [NUMBER])).status_code == 400
    assert (await _transfer_settings(setup, hours={**ALWAYS, "from": "25:00"})).status_code == 400
    assert (await _transfer_settings(setup)).json()["transfer_numbers"] == STAFF


def test_business_hours():
    sunday_noon = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)  # 12:00 in Jerusalem
    assert voice_transfer.within_hours(None, sunday_noon)
    assert not voice_transfer.within_hours(None, sunday_noon + timedelta(hours=5))  # 17:00
    assert not voice_transfer.within_hours(None, sunday_noon - timedelta(days=1))  # Saturday
    night = {"days": [0], "from": "22:00", "to": "06:00"}
    assert voice_transfer.within_hours(night, sunday_noon + timedelta(hours=11))
    assert not voice_transfer.within_hours(night, sunday_noon)


async def test_transfer_dials_in_order_with_a_whisper(setup, calls_api):
    await _transfer_settings(setup)
    answer, task, stream = await _escalate(setup)
    await asyncio.wait_for(task, 5)
    assert answer["status"] == "transferring" and "mark" in stream.events()  # said before the call moves
    [(path, twiml)] = calls_api
    assert path == "Calls/CA1.json" and STAFF[0] in twiml and STAFF[1] not in twiml
    assert f'callerId="{NUMBER}"' in twiml and 'timeout="15"' in twiml

    whisper = await _post(setup, _address(twiml, "<Number url"))
    assert "Call from a customer, about: Broken valve" in whisper.text
    assert (await _post(setup, _address(twiml, "action"), token="wrong")).status_code == 403
    second = (await _post(setup, _address(twiml, "action"), DialCallStatus="no-answer")).text
    assert STAFF[1] in second
    assert "<Hangup/>" in (await _post(setup, _address(second, "action"), DialCallStatus="completed")).text
    assert await _lines(setup) == [
        "transferring the call to the team", f"No answer from {STAFF[0]}", f"Transferred to {STAFF[1]}",
    ]


async def test_no_answer_leads_to_a_voicemail_and_staff_hear_of_it(setup, calls_api):
    async with setup.factory() as session:
        session.add(WebhookEndpoint(
            company_id="acme_test", url="https://example.com/hook", secret_enc="x", events=["handoff.requested"],
        ))
        await session.commit()
    await _transfer_settings(setup, STAFF[:1])
    _answer, task, _stream = await _escalate(setup)
    await asyncio.wait_for(task, 5)
    offered = (await _post(setup, _address(calls_api[0][1], "action"), DialCallStatus="busy")).text
    assert "press 1" in offered and "<Record" not in offered
    assert "<Record" not in (await _post(setup, _address(offered, "action"), Digits="2")).text
    recording = (await _post(setup, _address(offered, "action"), Digits="1")).text
    assert 'maxLength="120"' in recording
    url = "https://api.twilio.com/2010-04-01/Accounts/AC1/Recordings/RE1"
    for _ in range(2):  # a repeated callback changes nothing
        done = await _post(
            setup, _address(recording, "recordingStatusCallback"), RecordingUrl=url, RecordingStatus="completed",
            RecordingDuration="12",
        )
        assert done.status_code == 200
    assert (await _lines(setup)).count("Voicemail left (12s)") == 1
    [conversation] = await _all(setup.factory, Conversation)
    assert (conversation.handled_by, conversation.escalation_summary) == ("human", "Broken valve")
    assert [row.user_id for row in await _all(setup.factory, Notification)] == ["dana"]
    assert [row.event for row in await _all(setup.factory, WebhookDelivery)] == ["handoff.requested"]


async def test_outside_hours_offers_a_voicemail(setup, calls_api):
    await _transfer_settings(setup, hours={**ALWAYS, "days": []})
    answer, task, _stream = await _escalate(setup)
    assert answer["status"] == "no_one_available" and "leave a message" in answer["note"]
    assert calls_api == [] and not task.done()
    setup.gemini.push(_call("escalate_to_human", summary="Broken valve", voicemail=True))
    await asyncio.wait_for(task, 5)
    [(_path, twiml)] = calls_api
    assert "<Record" in twiml and "<Dial" not in twiml


async def test_a_failed_transfer_keeps_the_call(setup, monkeypatch):
    async def call(*_args, **_kwargs):
        raise twilio.TwilioError("no")

    await _transfer_settings(setup)
    monkeypatch.setattr(twilio, "call", call)
    _answer, task, stream = await _escalate(setup)
    await _until(lambda: voice_call.TRANSFER_FAILED in setup.gemini.texts)
    assert not task.done()
    stream.hang_up()
    await asyncio.wait_for(task, 5)


async def test_reaching_the_limit_during_a_call_ends_it_politely(setup, calls_api, monkeypatch):
    monkeypatch.setattr(voice_call, "USAGE_CHECK_SECONDS", 0.2)
    async with setup.factory() as session:
        await session.execute(update(Customer).where(Customer.id == "acme_test").values(monthly_limit_ils=0.01))
        await session.commit()
    setup.gemini.on_greeting = [_said("Welcome"), _usage(), _done()]  # this call alone passes the limit
    setup.gemini.on_text = [_said("I have to end the call now."), _done()]
    stream, task = await _connect(setup)
    await asyncio.wait_for(task, 5)
    assert setup.gemini.texts == [voice_call.LIMIT_GOODBYE] and stream.events()[-1] == "mark"
    [(_path, twiml)] = calls_api
    assert "<Gather" in twiml
    assert len(await _all(setup.factory, GeminiCall)) == 1


async def test_calls_at_once_are_capped(setup):
    for number in range(3):
        assert "<Stream" in (await _ring(setup, call_sid=f"CA{number}")).text
    busy = (await _ring(setup, call_sid="CA9")).text
    assert "כל הקווים תפוסים" in busy and "<Hangup/>" in busy and "<Stream" not in busy
    async with setup.factory() as session:
        await session.execute(update(VoiceCall).where(VoiceCall.call_sid == "CA0").values(ended_at=utcnow()))
        await session.commit()
    assert "<Stream" in (await _ring(setup, call_sid="CA9")).text


async def test_only_the_companys_staff_can_play_a_voicemail(setup, monkeypatch):
    fetched = []

    async def recording(account_sid, token, recording_sid):
        fetched.append((account_sid, token, recording_sid))

        async def chunks():
            yield b"ID3"
            yield b"audio"

        return chunks()

    monkeypatch.setattr(twilio, "recording", recording)
    async with setup.factory() as session:
        await save_customer(session, customer_id="other_test", name="Other", agents=[AGENT], sources=[])
        session.add(User(id="sam", customer_id="acme_test", name="Sam", role="support", allowed_agents=[]))
        session.add(User(id="emp", customer_id="acme_test", name="Emp", role="employee", allowed_agents=[]))
        session.add(User(id="eve", customer_id="other_test", name="Eve", role="admin", allowed_agents=[]))
        session.add(Conversation(id="v1", customer_id="acme_test", agent_name=AGENT, channel="voice"))
        await session.commit()
        for sid, line in (("RE1", {"text": "Voicemail left", "recording": "RE1"}), ("RE2", {
            "text": "Voicemail left: https://api.twilio.com/2010-04-01/Accounts/AC1/Recordings/RE2",
        })):
            await add_message(session, conversation_id="v1", run_id=None, role="user", type="event", content=line)

        async def signed(user: str, company: str) -> dict:
            token = await open_staff_session(session, user_id=user, customer_id=company, platform_admin=False)
            return {"X-Staff-Session": token}

        sam, emp, eve = await signed("sam", "acme_test"), await signed("emp", "acme_test"), await signed("eve", "other_test")

    for sid in ("RE1", "RE2"):
        played = await setup.client.get(f"/conversations/v1/recordings/{sid}", headers=sam)
        assert (played.status_code, played.content) == (200, b"ID3audio")
        assert played.headers["content-type"] == "audio/mpeg"
    assert fetched == [(SID, TOKEN, "RE1"), (SID, TOKEN, "RE2")]

    path = "/conversations/v1/recordings/RE1"
    assert (await setup.client.get(path)).status_code == 401
    assert (await setup.client.get(path, headers=emp)).status_code == 403
    assert (await setup.client.get(path, headers=eve)).status_code == 404
    assert (await setup.client.get(path, headers=ADMIN)).status_code == 403
    assert (await setup.client.get("/conversations/v1/recordings/RE9", headers=sam)).status_code == 404
    assert len(fetched) == 2
