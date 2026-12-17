"""JobAgent: a job on LiveKit (spec 011, plan "Key design points").

The agent's instructions are the job's (read at call start) and its tools are the job's tool specs, built at runtime
(tools.py). Its llm_node wraps LiveKit's default node: tool-call chunks pass through unchanged, and the text is cut
into sentences, each run through the call's speech filter (code-like text dropped, then phone numbers spelled, then
the job's spoken-text hook, then the "Okay." rewrite, then the job's once-only lines, then ``agent_speaking``;
controller/speech.py). Only what the filter keeps leaves the node, so a dropped sentence is neither spoken, shown on
the page, nor kept in the LLM context (contracts/job-interface.md guarantee 5). Each sentence ends its own TTS
segment (FlushSentinel), so it is synthesised as soon as it is complete, as the Pipecat head does.

What the agent has said counts only once it was played (the bridge's ``agent_played``), so a tool call that comes after
a sentence in the same step waits until that sentence has played, and is not run when the caller cut it off: the agent
answers the caller first (live call 20261214-073014 confirmed an order on an address nobody heard).

Preemptive generation: LiveKit may run llm_node while the caller's turn is not final yet and discard the run if the
caller goes on. The filter has effects on the call (it notes what the agent said, and a goodbye line ends the call),
so a run that answers a caller line not yet in the conversation reads the LLM's stream ahead but holds its text back
until LiveKit commits that line (conversation_item_added), which it does only for the run it keeps, before any of the
run's speech or tool calls start. A discarded run is cancelled before that and leaves no trace.

While the caller is speaking again, or Whisper is still busy with their next words, the reply waits (hold.py): before
each piece of the LLM's stream leaves the node (so neither speech nor tool calls start), before a reply's first audio
(the synthesis takes a while) and before a tool runs. New words discard it, and one reply answers both lines.

The LLM stage of each turn's latency line is measured here (llm_stage_secs): from the later of the node's start and
the commit of the caller's line to the first raw text token. LiveKit's own llm_node_ttft for a preemptive run counts
the time held at the commit gate, which is endpointing, not the LLM.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterable, AsyncIterator, Callable
from typing import Any

from livekit import rtc
from livekit.agents import Agent, ModelSettings, RunContext, StopResponse, llm, stt
from livekit.agents.types import FlushSentinel
from loguru import logger

from order_agent.config import Settings
from order_agent.controller.session import CallSession
from order_agent.controller.speech import SpokenTextGuard
from order_agent.controller.tools import END_CALL, HAND_OVER
from order_agent.heads.livekit.call_recording import CallRecording
from order_agent.heads.livekit.hold import CallerSpeech, ReplyHold
from order_agent.heads.livekit.sentences import SentenceCutter
from order_agent.heads.livekit.stt_chain import RecogniserChain
from order_agent.heads.livekit.tools import JobTools


def _outcome(arguments: str) -> str:
    try:
        value = json.loads(arguments or "{}")
    except ValueError:
        return ""
    return str(value.get("outcome", "")) if isinstance(value, dict) else ""


async def _held_until(source: AsyncIterable[Any], gate: asyncio.Event) -> AsyncIterator[Any]:
    """``source`` read ahead in the background (the LLM keeps streaming) and passed on once ``gate`` is set."""
    queue: asyncio.Queue = asyncio.Queue()
    done = object()

    async def pump() -> None:
        try:
            async for item in source:
                queue.put_nowait(item)
        finally:
            queue.put_nowait(done)

    task = asyncio.ensure_future(pump())
    try:
        await gate.wait()
        while (item := await queue.get()) is not done:
            yield item
        await task  # re-raise an LLM error
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def _content(chunk: Any) -> str:
    if isinstance(chunk, str):
        return chunk
    if isinstance(chunk, llm.ChatChunk) and chunk.delta is not None:
        return chunk.delta.content or ""
    return ""


async def _nothing() -> AsyncIterator[Any]:
    return
    yield


class JobAgent(Agent):
    """``machine``: says whether the far end turned out to be a machine (a voicemail): its words get no reply.
    ``away``: says whether the agent is out of the conversation (it connects the caller with a person): what is said
    meanwhile is not for it, so it is neither kept nor sent to the LLM. ``recording``: saves the caller's audio and
    transcripts (ORDER_AGENT_SAVE_AUDIO)."""

    def __init__(self, call: CallSession, *, acknowledge: bool = True, machine: Callable[[], bool] | None = None,
                 away: Callable[[], bool] | None = None, recording: CallRecording | None = None) -> None:
        self._call = call
        self._recording = recording
        self._far_end_is_a_machine = machine or (lambda: False)
        self._away = away or (lambda: False)
        self._acknowledge = acknowledge
        self._job_tools = JobTools(call, on_call=self._on_tool_call, ready=self._tool_ready)
        super().__init__(instructions=call.instructions, tools=list(self._job_tools.tools))
        self._job_tools.bind(self)
        job = call.job
        self._guard = SpokenTextGuard(once_lines=job.once_lines(), spoken_text=job.spoken_text,
                                      on_spoken=call.agent_speaking, rewrite=call.after_acknowledgement)
        self._lines_forgotten = False  # once, after the caller answered a goodbye
        self._step_calls: list[str] = []  # tool names the current generation step has asked for
        self._step_spoke = False  # whether the current generation step has said something
        self._step_key: tuple[str, int] | None = None  # the step whose first tool call has been seen
        self._committed: set[str] = set()  # ids of the caller lines LiveKit has added to the conversation
        self._gates: dict[str, asyncio.Event] = {}
        self._clock: Callable[[], float] = time.monotonic
        self._commit_times: dict[str, float] = {}  # caller line id -> when LiveKit committed it
        self._llm_stages: dict[str, float] = {}  # caller line id -> the LLM stage of the reply's first text

        self._speech: CallerSpeech | None = None  # None: text mode, or a recogniser that does not report
        self._hold: ReplyHold | None = None  # the hold of the reply now leaving the node

    async def on_enter(self) -> None:
        self.session.on("conversation_item_added", self._on_item_added)
        self._speech = getattr(self.session.stt, "caller_speech", None)
        if self._speech is not None:
            self.session.on("user_state_changed", lambda ev: self._speech.caller_state(ev.new_state))

    def _on_item_added(self, ev: Any) -> None:
        item = ev.item
        if getattr(item, "type", None) == "message" and item.role == "user":
            self.caller_line_committed(item.id)

    async def on_user_turn_completed(self, turn_ctx: llm.ChatContext, new_message: llm.ChatMessage) -> None:
        """The caller's turn, before its reply. While a goodbye is ending the call: "bye" needs no reply, and any other
        words are answered, so the call goes on and the goodbye lines may be said again."""
        text = new_message.text_content or ""
        if self._away():
            raise StopResponse
        if self._far_end_is_a_machine():
            self._call.add_line("restaurant", text)  # as below: LiveKit does not add it
            raise StopResponse
        if self._call.caller_over_goodbye(text, more_coming=self._speech is not None and self._speech.pending):
            self._call.add_line("restaurant", text)  # LiveKit does not add the line of a turn without a reply
            raise StopResponse
        if self._call.goodbye_answered and not self._lines_forgotten:
            self._lines_forgotten = True
            self._guard.forget_lines()

    # --- hearing the caller

    def stt_node(self, audio: AsyncIterable[rtc.AudioFrame], model_settings: ModelSettings):
        """LiveKit's own node, plus two things that only apply when asked for. With a streaming recogniser (Deepgram,
        spec 013) its events pass through the chain that feeds CallerSpeech from them and reads their final text for
        rupees, and the audio is counted; with Whisper alone (``local``) they pass untouched, Whisper feeds
        CallerSpeech itself. With a recording the audio and the final transcripts are saved on the way. Neither may
        stop the agent hearing: an error in either is logged and the audio and events go on."""
        chain = getattr(self.session, "stt", None)
        chain = chain if isinstance(chain, RecogniserChain) else None
        if chain is None and self._recording is None:
            return Agent.default.stt_node(self, audio, model_settings)
        return self._heard(Agent.default.stt_node(self, self._tapped(audio, chain), model_settings), chain)

    async def _tapped(self, audio: AsyncIterable[rtc.AudioFrame], chain: RecogniserChain | None) -> AsyncIterator[rtc.AudioFrame]:
        async for frame in audio:
            if chain is not None:
                chain.audio_sent(frame)
            self._save(lambda recording: recording.push(frame))
            yield frame

    def _save(self, action: Callable[[CallRecording], None]) -> None:
        """Saving is off for the rest of the call after its first failure (a full disk must not make the agent deaf)."""
        recording = self._recording
        if recording is None:
            return
        try:
            action(recording)
        except Exception as exc:
            logger.warning(f"Saving the call's audio failed ({type(exc).__name__}: {exc}); it is off for the rest of the call")
            self._recording = None
            with contextlib.suppress(Exception):
                recording.close()

    async def _heard(self, events: AsyncIterable[stt.SpeechEvent | str], chain: RecogniserChain | None) -> AsyncIterator[Any]:
        try:
            async for event in events:
                if isinstance(event, stt.SpeechEvent):
                    if chain is not None:
                        try:
                            event = chain.heard(event)
                        except Exception:
                            logger.exception("Reading a speech event failed; it is passed on as it is")
                    if event.type == stt.SpeechEventType.FINAL_TRANSCRIPT and event.alternatives:
                        who = chain.recogniser if chain is not None else "whisper"
                        self._save(lambda recording: recording.note(who, event.alternatives[0].text))
                yield event
        finally:
            if chain is not None:
                chain.stream_ended()

    def stop_recording(self) -> None:
        """The call is over: the saved audio is finished."""
        if self._recording is not None:
            self._recording.close()

    # --- preemptive generation

    def caller_line_committed(self, item_id: str) -> None:
        """LiveKit added this caller line to the conversation: a run held back for it may go on."""
        self._committed.add(item_id)
        self._commit_times.setdefault(item_id, self._clock())
        gate = self._gates.pop(item_id, None)
        if gate is not None:
            gate.set()
        for stale in list(self._gates):  # runs for an earlier version of the turn were discarded
            self._gates.pop(stale)

    def commit_gate(self, chat_ctx: llm.ChatContext) -> asyncio.Event | None:
        """None when the run answers a caller line already in the conversation (or none); else the event set once
        LiveKit commits that line."""
        last = next((i for i in reversed(chat_ctx.items) if i.type == "message" and i.role == "user"), None)
        if last is None or last.id in self._committed:
            return None
        return self._gates.setdefault(last.id, asyncio.Event())

    # --- tools

    def _on_tool_call(self, name: str, ctx: RunContext) -> None:
        """Before each tool call: the first of a generation step reports the step's tool calls to the session and
        says the job's "Okay." if its policy gives one (open item O1, research R16).

        The "Okay." is a say() kept out of the chat context. It is queued while this step runs; the reply that
        follows the tool results is queued only after the tools finish, so the "Okay." plays first, while the
        follow-up LLM request is still running (tested in test_livekit_agent.py)."""
        handle = ctx.speech_handle
        key = (handle.id, handle.num_steps)
        if key == self._step_key:
            return
        self._step_key = key
        self._call.function_calls_started()
        if not self._acknowledge:
            return
        words = self._call.acknowledgement(self._step_calls or [name])
        if words:
            ctx.session.say(words, add_to_chat_ctx=False)

    async def _tool_ready(self, ctx: RunContext) -> bool:
        """Wait until the sentence this step said before the tool call has played, and for what the caller is saying
        meanwhile; False when the caller's words cut the reply off. An end_call that gives up is cut off only once per
        call, and one that ends a placed order never is."""
        name = ctx.function_call.name
        gives_up = name == END_CALL and self._call.job.answerable_goodbye(_outcome(ctx.function_call.arguments))
        if gives_up and self._call.goodbye_answered:
            return True
        if self._step_spoke:
            await ctx.wait_for_playout()
        if (hold := self._new_hold()) is not None:
            settled = asyncio.ensure_future(hold.settled())
            await ctx.speech_handle.wait_if_not_interrupted([settled])
            settled.cancel()
        if not ctx.speech_handle.interrupted:
            if name == HAND_OVER:  # it takes as long as a phone rings; the caller's words must not cancel it
                ctx.disallow_interruptions()
            return True
        if gives_up:
            self._call.end_call_cut_off()
        return name == END_CALL and not gives_up

    def _new_hold(self) -> ReplyHold | None:
        """A hold for a later moment of the reply now running; None when that reply has waited long enough."""
        if self._speech is None or (self._hold is not None and self._hold.released):
            return None
        return ReplyHold(self._speech)

    def _sync_tools(self, tools: list[llm.Tool]) -> None:
        """A step after a tool round sees tools the round added (update_tools only reaches the next turn)."""
        current = [t for t in self._job_tools.tools if isinstance(t, llm.Tool)]
        if {t.id for t in tools} != {t.id for t in current}:
            tools[:] = current

    # --- spoken text

    def llm_node(self, chat_ctx: llm.ChatContext, tools: list[llm.Tool], model_settings: ModelSettings):
        if self._away():  # LiveKit asks ahead for words that were on their way when it left
            return _nothing()
        self._step_calls, self._step_spoke = [], False
        self._sync_tools(tools)
        return self.timed_stream(chat_ctx, Agent.default.llm_node(self, chat_ctx, tools, model_settings))

    def timed_stream(self, chat_ctx: llm.ChatContext, source: AsyncIterable[Any]) -> AsyncIterator[Any]:
        """spoken_stream for one LLM run on ``chat_ctx``, noting the run's LLM stage for the caller line it answers."""
        started = self._clock()
        last = next((i for i in reversed(chat_ctx.items) if i.type == "message" and i.role == "user"), None)
        marks: dict[str, float] = {}

        async def stamped() -> AsyncIterator[Any]:
            async for chunk in source:
                if "text" not in marks and _content(chunk):
                    marks["text"] = self._clock()  # when the LLM's first text arrived, even if held at the gate
                yield chunk

        def first_text() -> None:
            if last is None or last.id in self._llm_stages or "text" not in marks:
                return  # the turn's first text only (a tool-only first step leaves it to the next step)
            ready = max(started, self._commit_times.get(last.id, started))
            self._llm_stages[last.id] = max(0.0, marks["text"] - ready)

        hold = ReplyHold(self._speech) if self._speech is not None else None
        return self.spoken_stream(stamped(), gate=self.commit_gate(chat_ctx), on_first_text=first_text, hold=hold)

    async def tts_node(self, text: AsyncIterable[str], model_settings: ModelSettings) -> AsyncIterator[Any]:
        first = True
        async with contextlib.aclosing(Agent.default.tts_node(self, text, model_settings)) as frames:
            async for frame in frames:
                if first and self.session.agent_state != "speaking" and (hold := self._new_hold()) is not None:
                    await hold.settled()
                first = False
                yield frame

    def llm_stage_secs(self, caller_line_id: str) -> float | None:
        """The LLM stage of the reply to this caller line (for the latency line); None when unknown."""
        return self._llm_stages.get(caller_line_id)

    async def spoken_stream(
        self, source: AsyncIterable[llm.ChatChunk | str | FlushSentinel], gate: asyncio.Event | None = None,
        on_first_text: Callable[[], None] | None = None, hold: ReplyHold | None = None,
    ) -> AsyncIterator[llm.ChatChunk | str | FlushSentinel]:
        """The LLM's stream with only the text the filter keeps, one sentence (and its end) at a time; with a
        ``gate``, nothing leaves (and the filter does not run) until the gate is set; with a ``hold``, nothing leaves
        while the caller's next words are still to come."""
        if gate is not None:
            source = _held_until(source, gate)
        cutter = SentenceCutter()
        first = True
        async for chunk in source:
            if hold is not None:
                await hold.settled()
                self._hold = hold
            content = _content(chunk)
            calls = chunk.delta.tool_calls if isinstance(chunk, llm.ChatChunk) and chunk.delta is not None else []
            self._step_calls += [c.name for c in calls]
            if content and on_first_text is not None:
                on_first_text()
                on_first_text = None
            ready = cutter.push(content) if content else []
            if calls:  # the words before a tool call leave first, the last sentence too: the tool waits for them
                ready += cutter.flush()
            for sentence in ready:
                async for out in self._speak(sentence, first):
                    first = False
                    yield out
            if not content:
                yield chunk  # tool calls, usage, provider extras and flushes pass through unchanged
            elif not isinstance(chunk, str) and (calls or chunk.delta.extra):  # the rest of it (e.g. a signature)
                yield chunk.model_copy(update={"delta": chunk.delta.model_copy(update={"content": None})})
        if hold is not None:
            await hold.settled()
        for sentence in cutter.flush():
            async for out in self._speak(sentence, first):
                first = False
                yield out

    async def _speak(self, sentence: str, first: bool) -> AsyncIterator[str | FlushSentinel]:
        kept = await self._guard(sentence, "sentence")
        if kept.strip():
            self._step_spoke = True
            yield kept if first else f" {kept}"
            yield FlushSentinel()


def build_agent(call: CallSession, settings: Settings, machine: Callable[[], bool] | None = None,
                away: Callable[[], bool] | None = None) -> JobAgent:
    """The call's agent; the "Okay." follows ORDER_AGENT_ACK as on the Pipecat head (on unless set to off), and the
    caller's audio is saved with ORDER_AGENT_SAVE_AUDIO (named by the call's start, like its report)."""
    recording = CallRecording(settings.save_audio, f"{call.started_at:%Y%m%d-%H%M%S}") if settings.save_audio else None
    return JobAgent(call, acknowledge=settings.acknowledge == "on", machine=machine, away=away, recording=recording)
