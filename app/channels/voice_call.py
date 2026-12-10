"""One phone call: Twilio's media stream on one side, a Gemini Live session on the other.

The call is a conversation with channel "voice". Its transcript is stored as it goes, and its cost is
recorded as one Gemini call with the tokens the session reported.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from dataclasses import dataclass, field, replace

from fastapi import WebSocket, WebSocketDisconnect
from google.genai import types

from app.channels import chat as shared
from app.channels import sms_chat, twilio, voice_transfer
from app.channels.voice_audio import INPUT_MIME, MODEL_OUT_RATE, FromPhone, ToPhone
from app.companies import current_company, load_company, overlay
from app.core import usage_limit
from app.core.changes import post_changes
from app.core.context_builder import (
    _clock, company_api_guide_section, connection_guides_section, insert_data_sources,
)
from app.core.registry import ToolSpec
from app.core.run_log import live_cost, record_tool_call
from app.core.runner import (
    VISITOR_BLOCKED_TOOLS, _execute_call, _for_model, _tool_context, visitor_records, with_api_connections,
)
from app.db.models import AgentRun, Conversation, GeminiCall, TwilioConnection, VoiceCall, utcnow
from app.db.repositories import add_message, create_conversation, create_run, finish_run
from app.knowledge.access import (
    declarations_for, effective_sources, records_enabled, sources_with_embeddings, visible_tools,
    without_unindexed_knowledge,
)
from app.knowledge.catalog import sources_section
from app.security.crypto import decrypt_text
from app.widgets import guest_contact

logger = logging.getLogger(__name__)

CHANNEL = "voice"
LANGUAGES = {"en": ("en-US", "English"), "he": ("he-IL", "Hebrew")}
VOICES = (
    "Zephyr", "Puck", "Charon", "Kore", "Fenrir", "Leda", "Orus", "Aoede", "Callirrhoe", "Autonoe",
    "Enceladus", "Iapetus", "Umbriel", "Algieba", "Despina", "Erinome", "Algenib", "Rasalgethi", "Laomedeia",
    "Achernar", "Alnilam", "Schedar", "Gacrux", "Pulcherrima", "Achird", "Zubenelgenubi", "Vindemiatrix",
    "Sadachbia", "Sadaltager", "Sulafat",
)
GREETINGS = {"en": "Hello, how can I help you?", "he": "שלום, איך אפשר לעזור?"}
GUIDE = (
    "You are on a live phone call, speaking to the caller. Give short spoken answers, with no lists, markdown, "
    "links or symbols read aloud. Ask one question at a time.\n"
    "Use your tools before answering anything about the company, and answer only from what they return. If they "
    "do not have the answer, say you do not know. Never say that you took down, sent "
    "or changed something unless a tool result says so.\n"
    "When a tool result says pending_approval, do not wait: tell the caller the team will confirm it. When a tool "
    "could not check, say you could not check that right now."
)
LEAD_GUIDE = (
    "To take a caller's details: first ask whether they want someone to contact them, and wait to hear a yes. "
    "Then ask their name and how to reach them. Ask them to spell an email address letter by letter. Read the name "
    "and the phone number or email back and have the caller confirm them before you call capture_lead."
)
TEXT_GUIDE = (
    "You may offer to text the caller a short summary or a link. Call send_follow_up_text only after the caller "
    "says yes to that offer."
)
TRANSFER_GUIDE = (
    "When the caller asks for a person, or you cannot help them, call escalate_to_human with a one-line summary "
    "and do what its result says. Set voicemail to true only after the caller agreed to leave a recorded message."
)
FOLLOW_UP = "send_follow_up_text"
ESCALATE = "escalate_to_human"
LEAD_TOOL = "capture_lead"
NOT_ON_CALLS = {ESCALATE}  # a call has its own, which transfers the call or takes a voicemail
VERIFY_MARK = "Captured by voice, verify."
# What Twilio sends as From when the caller withholds their number.
WITHHELD = {"+266696687", "+7378742833", "+2562533", "+8656696", "+86282452253"}
FILLER_AFTER = 1.5  # seconds a tool may take before the caller hears something
TOOL_TIMEOUT = 8.0
FILLER = "Say only a very short 'one moment, checking' to the caller, in {language}. Nothing else."
TIMED_OUT = {"error": "This could not be checked right now. Tell the caller you couldn't check it right now."}
GOODBYE = "The time for this call is up. Say in one short sentence that you have to end the call now, and say goodbye."
GOODBYE_SECONDS = 12  # the longest wait for the goodbye to be said and then played
LIMIT_GOODBYE = (
    "This call has to end now. Say in one or two short sentences that you have to end the call, and that the "
    "caller can ask for a callback by leaving a message after this. Say goodbye."
)
TRANSFER_FAILED = "The transfer did not work. Tell the caller, and offer to take their details instead."
USAGE_CHECK_SECONDS = 60
ANSWER_SECONDS = 20  # the longest wait for the current answer before ending a call at the usage limit


@dataclass
class Setup:
    company_id: str
    agent: object
    settings: object
    sources: list[str]
    conversation_id: str
    run_id: str
    greeting: str
    language: str
    voice: str
    company: object
    registry: object
    specs: list[ToolSpec]
    prompt_sections: tuple[str, ...]
    caller: str  # "" when withheld
    can_text: bool
    phone_number: str = ""
    account_sid: str = ""
    token: str = field(default="", repr=False)
    transfer_numbers: tuple[str, ...] = ()
    hours: dict | None = None
    ring_seconds: int = 20


def escalate_spec() -> ToolSpec:
    return ToolSpec(
        name=ESCALATE,
        description=(
            "Pass this phone call to a person: use it when the caller asks for one or you cannot help. "
            "With voicemail true it records the caller's message for the team instead."
        ),
        parameters={
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "One line on what the caller needs, for the staff."},
                "voicemail": {"type": "boolean", "description": "True only if the caller agreed to leave a message."},
            },
            "required": ["summary"],
        },
        implementation=None,
    )


def follow_up_spec() -> ToolSpec:
    return ToolSpec(
        name=FOLLOW_UP,
        description="Send one short text message to the caller's own number, after the caller said yes.",
        parameters={
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "Short plain text: a summary or a link."},
                "caller_said_yes": {"type": "boolean", "description": "True only if the caller agreed to get a text."},
            },
            "required": ["message", "caller_said_yes"],
        },
        implementation=None,
    )


async def prepare(
    factory, settings, agents: dict, registry, connection_id: str, caller: str
) -> Setup | None:
    """The caller's contact, the conversation and the run, with the widget's customer-facing agent and its tools."""
    async with factory() as session:
        connection = await session.get(TwilioConnection, connection_id)
        found = await shared.widget_agent(session, connection, agents) if connection else None
        if found is None or not connection.voice_enabled:
            return None
        widget, agent = found
        company_id = connection.company_id
        company = await load_company(session, settings, company_id)
        bound = overlay(settings, company)
        if caller in WITHHELD:
            caller = ""
        # The same tools a website visitor of this widget gets.
        agent = replace(agent, tools=[
            name for name in agent.tools if name not in VISITOR_BLOCKED_TOOLS and name not in NOT_ON_CALLS
        ])
        sources = await effective_sources(session, customer_id=company_id, user_id=None, agent=agent)
        agent, registry = with_api_connections(agent, registry, company)
        agent, sources = await visitor_records(session, agent, sources, company, company_id)
        embedded = await sources_with_embeddings(session, company_id, sources) if bound.semantic_search_enabled else set()
        names = without_unindexed_knowledge(
            visible_tools(agent, sources, records=records_enabled(bound)), embedded
        )
        specs = declarations_for(registry, names, sources)
        offered = [spec.name for spec in specs]
        prompt_sections = (
            await sources_section(session, agent=agent, customer_id=company_id, sources=sources, context={}),
            company_api_guide_section(bound, offered),
            connection_guides_section(company, offered),
        )
        can_text = bool(caller) and not await sms_chat.opted_out(session, company_id, caller)
        if can_text:
            specs = [*specs, follow_up_spec()]
        specs = [*specs, escalate_spec()]
        greeting = connection.voice_greeting.strip()
        language = connection.voice_language if connection.voice_language in LANGUAGES else "en"
        voice = connection.voice_name if connection.voice_name in VOICES else "Kore"
        name = caller or "Unknown caller"
        contact = await guest_contact(session, widget)
        contact.name, contact.phone = name, caller or None
        conversation = await create_conversation(
            session, customer_id=company_id, agent_name=widget.agent_name, user_id=None, trigger="chat", title=name
        )
        conversation.channel = CHANNEL
        conversation.channel_address = caller or None
        conversation.contact_id = contact.id
        await session.commit()
        run = await create_run(
            session, customer_id=company_id, agent_name=widget.agent_name, conversation_id=conversation.id, trigger="chat"
        )
        return Setup(
            company_id=company_id, agent=agent, settings=bound, sources=sources,
            conversation_id=conversation.id, run_id=run.id, greeting=greeting or GREETINGS[language],
            language=language, voice=voice, company=company, registry=registry, specs=specs,
            prompt_sections=prompt_sections, caller=caller, can_text=can_text,
            phone_number=connection.phone_number, account_sid=connection.account_sid,
            token=decrypt_text(settings, connection.token_enc),
            transfer_numbers=tuple(connection.voice_transfer_numbers or ()), hours=connection.voice_hours,
            ring_seconds=connection.voice_ring_seconds,
        )


def instructions(setup: Setup) -> str:
    bound = setup.settings
    description = (bound.company_description or "").strip()
    text = setup.agent.instructions.replace("{company_name}", bound.company_name)
    if not description:
        text = text.replace(" {company_description}.", "")
    text = text.replace("{company_description}", description).strip()
    extra = (bound.company_extra_instructions or "").strip()
    language = LANGUAGES[setup.language][1]
    for section in setup.prompt_sections:
        text = insert_data_sources(text, section)
    offered = {spec.name for spec in setup.specs}
    guides = [GUIDE, TRANSFER_GUIDE]
    if LEAD_TOOL in offered:
        guides.append(LEAD_GUIDE)
        if setup.caller:
            guides.append(f"The caller is calling from {setup.caller}; it is used as their phone number.")
    if setup.can_text:
        guides.append(TEXT_GUIDE)
    return "\n\n".join(
        part for part in (text, extra, f"Current date and time: {_clock(bound.timezone)}", "\n".join(guides), f"Speak {language}.") if part
    )


def live_config(setup: Setup) -> types.LiveConnectConfig:
    declarations = [
        types.FunctionDeclaration(name=spec.name, description=spec.description, parameters_json_schema=spec.parameters)
        for spec in setup.specs
    ]
    return types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=instructions(setup),
        speech_config=types.SpeechConfig(
            language_code=LANGUAGES[setup.language][0],
            voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=setup.voice)),
        ),
        tools=[types.Tool(function_declarations=declarations)] if declarations else None,
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )


def tool_line(name: str, result: dict) -> str:
    """The short transcript line for a tool call, with none of its data."""
    if name == ESCALATE:
        return {
            "transferring": "transferring the call to the team",
            "recording_voicemail": "taking a voicemail",
            "no_one_available": "no one was available to transfer to",
        }.get(result.get("status"), "tried, did not work: transfer the call")
    if name == LEAD_TOOL:
        text = "saved contact details (captured by voice, verify)"
    elif name == FOLLOW_UP:
        text = "sent a follow-up text"
    elif name.startswith(("search_", "list_", "read_", "find_", "describe_")):
        text = "looked up company information"
    elif name.startswith("company_api") or name.startswith("api_"):
        text = "checked the company system"
    else:
        text = name.replace("_", " ")
    if result.get("error"):
        return f"tried, did not work: {text}"
    if result.get("status") == "pending_approval":
        return f"waiting for approval: {text}"
    return text


class Call:
    def __init__(
        self, websocket: WebSocket, stream_sid: str, setup: Setup, *, factory, gemini, registry, agents,
        call_id: str = "", call_sid: str = "",
    ) -> None:
        self.call_id, self.call_sid = call_id, call_sid  # the VoiceCall row, and Twilio's id of the call
        self.handover = ""  # TwiML the call is to be moved to, once the assistant has said so
        self.wake = asyncio.Event()
        self.started, self.clock = utcnow(), time.monotonic()
        self.usage_row: str | None = None
        self.websocket = websocket
        self.stream_sid = stream_sid
        self.setup = setup
        self.factory = factory
        self.gemini = gemini
        self.registry = registry
        self.agents = agents
        self.model = setup.settings.server.voice_model
        self.session = None
        self.heard: list[str] = []  # the caller's words not stored yet
        self.said: list[str] = []  # the assistant's
        self.tokens = dict.fromkeys(("input", "output", "thinking", "cached", "audio_input", "audio_output"), 0)
        self.reported = False  # the session sent token counts
        self.to_model = FromPhone()
        self.to_phone = ToPhone()
        self.closing = False
        self.speaking = False  # a turn with audio has not finished
        self.unfinished = False  # that was so when time ran out
        self.farewell_audio = False
        self.farewell_said = asyncio.Event()
        self.farewell_played = asyncio.Event()
        self.going_away = False
        self.tool_tasks: set[asyncio.Task] = set()
        self.tool_lock = asyncio.Lock()  # one batch of tool calls at a time
        self.writing = False  # a tool that may add transcript lines is running
        self.texted = False

    async def run(self) -> None:
        self.started, self.clock = utcnow(), time.monotonic()
        error = None
        try:
            async with self.gemini.live(self.model, live_config(self.setup)) as session:
                self.session = session
                await session.send_client_content(
                    turns=types.Content(role="user", parts=[types.Part(
                        text=f"The call has started. Greet the caller by saying: {self.setup.greeting}"
                    )]),
                    turn_complete=True,
                )
                tasks = [asyncio.create_task(job()) for job in (self._from_phone, self._from_model, self._supervise)]
                try:
                    done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    # A write already started is finished, not cut off by the caller hanging up.
                    await asyncio.gather(*self.tool_tasks, return_exceptions=True)
                for task in done:
                    task.result()
        except WebSocketDisconnect:
            pass  # the caller hung up
        except Exception as exc:
            logger.exception("Voice call failed for company %s", self.setup.company_id)
            error = type(exc).__name__
        finally:
            await self._record(error)

    async def _from_phone(self) -> None:
        while True:
            message = json.loads(await self.websocket.receive_text())
            event = message.get("event")
            if event == "media" and not self.closing:  # nothing interrupts the goodbye
                audio = self.to_model(base64.b64decode(message["media"]["payload"]))
                await self.session.send_realtime_input(audio=types.Blob(data=audio, mime_type=INPUT_MIME))
            elif event == "mark" and (message.get("mark") or {}).get("name") == "bye":
                self.farewell_played.set()
            elif event == "stop":
                return

    async def _from_model(self) -> None:
        while True:  # receive() ends after each turn
            received = False
            async for message in self.session.receive():
                received = True
                await self._handle(message)
            if not received:
                return

    async def _handle(self, message) -> None:
        usage = getattr(message, "usage_metadata", None)
        if usage is not None:
            self._count(usage)
        if getattr(message, "go_away", None) is not None:
            self.going_away = True
            self.wake.set()
        called = getattr(message, "tool_call", None)
        if called is not None:
            # In the background, so the caller keeps being heard and answered while a tool runs.
            task = asyncio.create_task(self._answer_tools(called.function_calls or []))
            self.tool_tasks.add(task)
        content = getattr(message, "server_content", None)
        if content is None:
            return
        heard = getattr(content, "input_transcription", None)
        if heard is not None and heard.text:
            self.heard.append(heard.text)
        said = getattr(content, "output_transcription", None)
        if said is not None and said.text:
            await self._store("user", self.heard)
            self.said.append(said.text)
        turn = getattr(content, "model_turn", None)
        for part in getattr(turn, "parts", None) or []:
            blob = getattr(part, "inline_data", None)
            if blob is not None and blob.data:
                await self._play(blob.data, blob.mime_type or "")
        if getattr(content, "interrupted", False):
            # The caller started talking: drop what Twilio has queued.
            self.farewell_audio = False
            self.to_phone.reset()
            await self._send({"event": "clear"})
            await self._store("model", self.said)
        if getattr(content, "turn_complete", False):
            await self._store("user", self.heard)
            await self._store("model", self.said)
            self.speaking = False
            if self.unfinished:  # the end of what was being said, not the goodbye
                self.unfinished = self.farewell_audio = False
            elif self.farewell_audio:
                self.farewell_said.set()

    async def _play(self, pcm: bytes, mime_type: str) -> None:
        rate = mime_type.partition("rate=")[2]
        audio = self.to_phone(pcm, int(rate) if rate.isdigit() else MODEL_OUT_RATE)
        self.speaking = True
        if self.closing:
            self.farewell_audio = True
        if audio:
            await self._send({"event": "media", "media": {"payload": base64.b64encode(audio).decode()}})

    async def _send(self, message: dict) -> None:
        await self.websocket.send_text(json.dumps({**message, "streamSid": self.stream_sid}))

    async def _supervise(self) -> None:
        """Returning ends the call: it was handed over, reached its longest length or the company's usage limit.
        The Live API's notice that it will disconnect counts as time up."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, self.setup.settings.server.voice_max_minutes * 60)
        check = loop.time() + USAGE_CHECK_SECONDS
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), max(0.0, min(deadline, check) - loop.time()))
            except TimeoutError:
                pass
            self.wake.clear()
            if self.handover:
                if await self._hand_over():
                    return
            elif self.going_away or loop.time() >= deadline:
                await self._farewell(GOODBYE)
                return
            elif loop.time() >= check:
                check = loop.time() + USAGE_CHECK_SECONDS
                if await self._over_limit():
                    await self._finish_answer()
                    if self.handover:  # a transfer asked for meanwhile still happens
                        self.wake.set()
                        continue
                    await self._farewell(LIMIT_GOODBYE)
                    await self._redirect(voice_transfer.offer(self._base(), self.call_id, self.setup.language))
                    return

    async def _farewell(self, instruction: str) -> None:
        self.closing, self.unfinished = True, self.speaking
        self.farewell_audio = False
        self.farewell_said.clear()
        await self._last_words(instruction)

    async def _last_words(self, instruction: str = "") -> None:
        """Wait until the closing sentence was said and has been played to the caller."""
        try:
            async with asyncio.timeout(GOODBYE_SECONDS):
                if instruction:
                    await self.session.send_realtime_input(text=instruction)
                await self.farewell_said.wait()
                await self._send({"event": "mark", "mark": {"name": "bye"}})  # echoed once it has played
                await self.farewell_played.wait()
        except TimeoutError:
            logger.warning("The goodbye did not finish in time")

    async def _finish_answer(self) -> None:
        loop = asyncio.get_running_loop()
        end = loop.time() + ANSWER_SECONDS
        while loop.time() < end and (self.speaking or any(not task.done() for task in self.tool_tasks)):
            await asyncio.sleep(0.05)

    async def _hand_over(self) -> bool:
        """Say it first, then move the call. When Twilio refuses, the conversation goes on."""
        await self._last_words()
        twiml, self.handover = self.handover, ""
        if await self._redirect(twiml):
            return True
        self.closing = self.farewell_audio = False
        self.farewell_said.clear()
        self.farewell_played.clear()
        await self._tell(TRANSFER_FAILED)
        return False

    async def _redirect(self, twiml: str) -> bool:
        if not self.call_sid:
            return False
        # Moving the call ends the stream, which must not cut the request off.
        task = asyncio.create_task(
            voice_transfer.redirect(self.setup.account_sid, self.setup.token, self.call_sid, twiml)
        )
        self.tool_tasks.add(task)
        try:
            await asyncio.shield(task)
        except twilio.TwilioError as exc:
            logger.warning("Could not redirect a call for company %s: %s", self.setup.company_id, exc)
            self.tool_tasks.discard(task)
            return False
        return True

    def _base(self) -> str:
        return self.setup.settings.server.public_base_url

    async def _over_limit(self) -> bool:
        """This call's cost so far is saved first, so it counts against the limit along with everything else."""
        try:
            async with self.factory() as session:
                await self._save_usage(session)
                return await usage_limit.blocked(session, self.setup.settings.server, self.setup.company_id)
        except Exception:
            logger.exception("Could not check the usage limit during a call")
            return False

    async def _save_usage(self, session) -> None:
        """The call's one Gemini record, written as the call goes and again when it ends."""
        if not self.reported:
            return
        tokens = self.tokens
        row = await session.get(GeminiCall, self.usage_row) if self.usage_row else None
        if row is None:
            row = GeminiCall(
                run_id=self.setup.run_id, conversation_id=self.setup.conversation_id, call_number=1,
                started_at=self.started, model=self.model, tool_names=[spec.name for spec in self.setup.specs],
                trigger=CHANNEL, response_kind="audio",
            )
            session.add(row)
        row.finished_at, row.duration_ms = utcnow(), int((time.monotonic() - self.clock) * 1000)
        row.input_tokens, row.output_tokens = tokens["input"], tokens["output"]
        row.thinking_tokens, row.cached_tokens = tokens["thinking"], tokens["cached"]
        row.cost = live_cost(self.model, tokens, self.started)
        await session.commit()
        self.usage_row = row.id

    async def _store(self, role: str, buffer: list[str]) -> None:
        if self.writing:  # message numbers are taken one writer at a time; the words are stored right after
            return
        text = "".join(buffer).strip()
        buffer.clear()
        if not text:
            return
        async with self.factory() as session:
            await add_message(
                session, conversation_id=self.setup.conversation_id, run_id=self.setup.run_id, role=role,
                type="text", content={"text": text},
            )

    def _count(self, usage) -> None:
        def number(name: str) -> int:
            return int(getattr(usage, name, None) or 0)

        def audio(name: str) -> int:
            return sum(
                int(row.token_count or 0)
                for row in getattr(usage, name, None) or []
                if str(getattr(row.modality, "value", row.modality)).upper() == "AUDIO"
            )

        self.reported = True
        for key, value in (
            ("input", number("prompt_token_count") + number("tool_use_prompt_token_count")),
            ("output", number("response_token_count")),
            ("thinking", number("thoughts_token_count")),
            ("cached", number("cached_content_token_count")),
            ("audio_input", audio("prompt_tokens_details")),
            ("audio_output", audio("response_tokens_details")),
        ):
            self.tokens[key] += value  # each turn is billed for what it reports

    async def _answer_tools(self, calls) -> None:
        async with self.tool_lock:
            responses, filled = [], False
            for call in calls:
                job = asyncio.create_task(self._run_tool(call.id, call.name, dict(call.args or {})))
                done, _pending = await asyncio.wait({job}, timeout=None if filled else FILLER_AFTER)
                if not done and not self.closing:
                    filled = True
                    await self._tell(FILLER.format(language=LANGUAGES[self.setup.language][1]))
                responses.append(types.FunctionResponse(id=call.id, name=call.name, response=await job))
            if responses:
                if self.handover:  # what the assistant says next is its last words
                    self.closing, self.unfinished, self.farewell_audio = True, False, False
                    self.farewell_said.clear()
                try:
                    await self.session.send_tool_response(function_responses=responses)
                except Exception:
                    logger.info("The call ended before a tool result could be sent")
                if self.handover:
                    self.wake.set()

    async def _tell(self, text: str) -> None:
        try:
            await self.session.send_realtime_input(text=text)
        except Exception:
            logger.info("The call ended before the filler could be sent")

    async def _run_tool(self, call_id: str, name: str, args: dict) -> dict:
        """One tool call, through the same execution path as a chat run."""
        setup = self.setup
        spec = next((item for item in setup.specs if item.name == name), None)
        if spec is None:
            return {"error": "That tool is not available on a call."}
        if name == LEAD_TOOL:
            if not str(args.get("phone") or "").strip() and setup.caller:
                args["phone"] = setup.caller
            args["summary"] = f"{VERIFY_MARK} {args.get('summary') or ''}".strip()
        own = name in (FOLLOW_UP, ESCALATE)  # tools of the call itself, not in the registry
        stored = spec if own else setup.registry.get(name)
        self.writing = bool(stored and stored.effects(args)) or name == LEAD_TOOL
        started, clock = utcnow(), time.monotonic()
        shown_args, sent_chars, truncated = args, 0, False
        try:
            async with asyncio.timeout(TOOL_TIMEOUT + 0.5):  # the tool's own limit comes first, and cleans up
                if name == FOLLOW_UP:
                    result = await self._follow_up(args)
                elif name == ESCALATE:
                    result = await self._escalate(args)
                else:
                    result, shown_args, sent_chars, truncated = await self._execute(call_id, name, args)
        except TimeoutError:
            result = TIMED_OUT
        except Exception:
            logger.exception("A tool failed during a call")
            result = {"error": "That did not work."}
        duration = time.monotonic() - clock
        if "error" in result and duration >= TOOL_TIMEOUT * 0.9:  # the tool's own limit ran out first
            result = TIMED_OUT
        shown = result
        if not own:
            shown, sent_chars, truncated = _for_model(
                name, shown_args, setup.registry.get(name), result, setup.settings, sent_chars, truncated
            )
        try:
            self.writing = False
            await self._store("user", self.heard)
            self.writing = True
            async with self.factory() as session:
                await record_tool_call(
                    session, run_id=setup.run_id, conversation_id=setup.conversation_id, gemini_call_number=1,
                    name=name, started_at=started, finished_at=utcnow(), duration_ms=int(duration * 1000),
                    arguments=shown_args, result=result,
                    result_chars=sent_chars or len(json.dumps(shown, ensure_ascii=False, default=str)),
                    truncated_before_model=truncated,
                )
                await add_message(
                    session, conversation_id=setup.conversation_id, run_id=setup.run_id, role="user",
                    type="event", content={"text": tool_line(name, result)},
                )
        finally:
            self.writing = False
        await self._store("user", self.heard)
        return shown

    async def _execute(self, call_id: str, name: str, args: dict) -> tuple[dict, dict, int, bool]:
        setup = self.setup
        current_company.set(setup.company)  # this task's own context
        # Work inside a tool, such as a CRM push, must give up before the whole call does.
        settings = setup.settings.model_copy(update={"tool_timeout_seconds": TOOL_TIMEOUT * 0.75})
        async with self.factory() as session:
            ctx = _tool_context(
                agent=setup.agent, settings=settings, session=session, customer_id=setup.company_id, user_id=None,
                conversation_id=setup.conversation_id, run_id=setup.run_id, context={}, delegation_depth=0,
                gemini=self.gemini, registry=setup.registry, agents=self.agents, data_sources=setup.sources,
            )
            ctx.caller = "visitor"
            result, approval_id, clean, sent_chars, truncated = await _execute_call(
                call_content={"id": call_id, "name": name, "args": args}, ctx=ctx, agent=setup.agent,
                registry=setup.registry, settings=setup.settings, max_seconds=TOOL_TIMEOUT,
            )
            await session.commit()
        if approval_id:
            result = {**result, "note": "Do not wait. Tell the caller the team will confirm."}
        return result, clean, sent_chars, truncated

    async def _escalate(self, args: dict) -> dict:
        """Decide where the call goes. It moves after the assistant has told the caller."""
        setup = self.setup
        summary = " ".join(str(args.get("summary") or "").split())[:200] or "not said"
        if self.call_id:
            async with self.factory() as session:
                row = await session.get(VoiceCall, self.call_id)
                if row is not None:
                    row.summary = summary
                    await session.commit()
        if args.get("voicemail") is True and self.call_sid:
            self.handover = voice_transfer.record(self._base(), self.call_id, setup.language)
            return {"status": "recording_voicemail", "note": "Say only that they can leave a message after the tone."}
        if self.call_sid and setup.transfer_numbers and voice_transfer.within_hours(setup.hours):
            self.handover = voice_transfer.dial(
                self._base(), self.call_id, list(setup.transfer_numbers), 0, setup.phone_number, setup.ring_seconds
            )
            return {"status": "transferring", "note": "Say only that you are transferring the call now."}
        return {
            "status": "no_one_available",
            "note": "No one can take the call now. Say so and ask whether they want to leave a message. "
            "Only if they say yes, call escalate_to_human again with voicemail true.",
        }

    async def _follow_up(self, args: dict) -> dict:
        """A text to the number that is calling, and nowhere else."""
        setup = self.setup
        message = str(args.get("message") or "").strip()
        if args.get("caller_said_yes") is not True:
            return {"error": "Ask the caller whether they want a text, and send it only if they say yes."}
        if not message:
            return {"error": "message is required."}
        if self.texted:
            return {"error": "A text was already sent on this call."}
        async with self.factory() as session:
            try:
                await sms_chat.send_sms(session, setup.settings, setup.company_id, setup.caller, message[:600])
            except (RuntimeError, twilio.TwilioError) as exc:
                return {"error": str(exc)}
        self.texted = True
        return {"sent": True}

    async def _record(self, error: str | None) -> None:
        self.writing = False
        await self._store("user", self.heard)
        await self._store("model", self.said)
        async with self.factory() as session:
            await self._save_usage(session)
            conversation = await session.get(Conversation, self.setup.conversation_id)
            if conversation is not None:
                conversation.updated_at = utcnow()
            run = await session.get(AgentRun, self.setup.run_id)
            await finish_run(
                session, run, status="failed" if error else "completed", steps=1, input_tokens=None,
                output_tokens=None, error=error,
            )
            try:
                await post_changes(session, run_id=self.setup.run_id, conversation_id=self.setup.conversation_id)
            except Exception:
                logger.exception("Could not post the changes message")
