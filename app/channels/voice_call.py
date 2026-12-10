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
from dataclasses import dataclass

from fastapi import WebSocket, WebSocketDisconnect
from google.genai import types

from app.channels import chat as shared
from app.channels.voice_audio import INPUT_MIME, MODEL_OUT_RATE, FromPhone, ToPhone
from app.companies import load_company, overlay
from app.core.run_log import live_cost, record_tool_call
from app.core.types import ToolContext
from app.db.models import AgentRun, Conversation, GeminiCall, TwilioConnection, utcnow
from app.db.repositories import add_message, create_conversation, create_run, finish_run
from app.knowledge.access import effective_sources, sources_with_embeddings
from app.knowledge import records
from app.tools.basic.common import search_knowledge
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
    "Your only tool is search_knowledge. Use it before answering anything about the company, and answer only "
    "from what it returns. If it does not have the answer, say you do not know. You cannot take down details, "
    "send anything, make changes or transfer the call, so never say that you did or will."
)
TOOL_NAME = "search_knowledge"
TOOL_DESCRIPTION = "Search the company's website and documents by meaning. Returns the passages that match."
TOOL_PARAMETERS = {
    "type": "object",
    "properties": {"query": {"type": "string", "description": "What to look for."}},
    "required": ["query"],
}
GOODBYE = "The time for this call is up. Say in one short sentence that you have to end the call now, and say goodbye."
GOODBYE_SECONDS = 12  # the longest wait for the goodbye to be said and then played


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


async def prepare(factory, settings, agents: dict, connection_id: str, caller: str) -> Setup | None:
    """The caller's contact, the conversation and the run, with the widget's customer-facing agent."""
    async with factory() as session:
        connection = await session.get(TwilioConnection, connection_id)
        found = await shared.widget_agent(session, connection, agents) if connection else None
        if found is None or not connection.voice_enabled:
            return None
        widget, agent = found
        company_id = connection.company_id
        bound = overlay(settings, await load_company(session, settings, company_id))
        allowed = [
            source
            for source in await effective_sources(session, customer_id=company_id, user_id=None, agent=agent)
            if source != records.SOURCE  # the site and documents only
        ]
        embedded = await sources_with_embeddings(session, company_id, allowed) if bound.semantic_search_enabled else set()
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
            company_id=company_id, agent=agent, settings=bound, sources=[s for s in allowed if s in embedded],
            conversation_id=conversation.id, run_id=run.id, greeting=greeting or GREETINGS[language],
            language=language, voice=voice,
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
    return "\n\n".join(part for part in (text, extra, GUIDE, f"Speak {language}.") if part)


def live_config(setup: Setup) -> types.LiveConnectConfig:
    tool = types.FunctionDeclaration(
        name=TOOL_NAME, description=TOOL_DESCRIPTION, parameters_json_schema=TOOL_PARAMETERS
    )
    return types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=instructions(setup),
        speech_config=types.SpeechConfig(
            language_code=LANGUAGES[setup.language][0],
            voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=setup.voice)),
        ),
        tools=[types.Tool(function_declarations=[tool])],
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )


class Call:
    def __init__(self, websocket: WebSocket, stream_sid: str, setup: Setup, *, factory, gemini, registry, agents) -> None:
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
        self.go_away = asyncio.Event()

    async def run(self) -> None:
        started, clock = utcnow(), time.monotonic()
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
                tasks = [asyncio.create_task(job()) for job in (self._from_phone, self._from_model, self._time_limit)]
                try:
                    done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                for task in done:
                    task.result()
        except WebSocketDisconnect:
            pass  # the caller hung up
        except Exception as exc:
            logger.exception("Voice call failed for company %s", self.setup.company_id)
            error = type(exc).__name__
        finally:
            await self._record(started, int((time.monotonic() - clock) * 1000), error)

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
            self.go_away.set()
        called = getattr(message, "tool_call", None)
        if called is not None:
            await self._answer_tools(called.function_calls or [])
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

    async def _time_limit(self) -> None:
        """Returning ends the call. The Live API's notice that it will disconnect counts as time up."""
        try:
            await asyncio.wait_for(self.go_away.wait(), max(0.0, self.setup.settings.server.voice_max_minutes * 60))
        except TimeoutError:
            pass
        self.closing, self.unfinished = True, self.speaking
        try:
            async with asyncio.timeout(GOODBYE_SECONDS):
                await self.session.send_realtime_input(text=GOODBYE)
                await self.farewell_said.wait()
                await self._send({"event": "mark", "mark": {"name": "bye"}})  # echoed once it has played
                await self.farewell_played.wait()
        except TimeoutError:
            logger.warning("The goodbye did not finish in time")

    async def _store(self, role: str, buffer: list[str]) -> None:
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
        responses = []
        for call in calls:
            result = await self._search(call.name, dict(call.args or {}))
            responses.append(types.FunctionResponse(id=call.id, name=call.name, response=result))
        if responses:
            await self.session.send_tool_response(function_responses=responses)

    async def _search(self, name: str, args: dict) -> dict:
        """The existing knowledge search, over each of the agent's sources."""
        if name != TOOL_NAME:
            return {"error": "That tool is not available on a call."}
        setup = self.setup
        query = str(args.get("query") or "").strip()
        if not query:
            return {"error": "query is required."}
        started, clock = utcnow(), time.monotonic()
        try:
            async with self.factory() as session:
                ctx = ToolContext(
                    agent_name=setup.agent.name, customer_id=setup.company_id, user_id=None,
                    conversation_id=setup.conversation_id, run_id=setup.run_id, settings=setup.settings,
                    session=session, permissions=setup.agent.permissions, context={}, delegation_depth=0,
                    gemini=self.gemini, registry=self.registry, agents=self.agents, data_sources=setup.sources,
                    parent_conversation_id=None, parent_run_id=None,
                )
                found = [await search_knowledge(ctx, source, query, top_k=4) for source in setup.sources]
                passages = sorted(
                    (item for one in found for item in one.get("passages") or []),
                    key=lambda item: item["score"], reverse=True,
                )[:4]
                result: dict = {"passages": [{"name": p["name"], "passage": p["passage"]} for p in passages]}
                if not passages:
                    errors = [one["error"] for one in found if one.get("error")]
                    result["note"] = errors[0] if errors else "Nothing was found in the company's knowledge."
                await record_tool_call(
                    session, run_id=setup.run_id, conversation_id=setup.conversation_id, gemini_call_number=1,
                    name=name, started_at=started, finished_at=utcnow(),
                    duration_ms=int((time.monotonic() - clock) * 1000), arguments={"query": query}, result=result,
                    result_chars=len(json.dumps(result, ensure_ascii=False, default=str)), truncated_before_model=False,
                )
                await session.commit()
            return result
        except Exception:
            logger.exception("Knowledge search failed during a call")
            return {"error": "The search failed."}

    async def _record(self, started, duration_ms: int, error: str | None) -> None:
        await self._store("user", self.heard)
        await self._store("model", self.said)
        tokens = self.tokens
        async with self.factory() as session:
            if self.reported:
                session.add(GeminiCall(
                    run_id=self.setup.run_id, conversation_id=self.setup.conversation_id, call_number=1,
                    started_at=started, finished_at=utcnow(), duration_ms=duration_ms, model=self.model,
                    input_tokens=tokens["input"], output_tokens=tokens["output"],
                    thinking_tokens=tokens["thinking"], cached_tokens=tokens["cached"],
                    tool_names=[TOOL_NAME], trigger=CHANNEL, response_kind="audio",
                    cost=live_cost(self.model, tokens, started),
                ))
                await session.commit()
            conversation = await session.get(Conversation, self.setup.conversation_id)
            if conversation is not None:
                conversation.updated_at = utcnow()
            run = await session.get(AgentRun, self.setup.run_id)
            await finish_run(
                session, run, status="failed" if error else "completed", steps=1, input_tokens=None,
                output_tokens=None, error=error,
            )
