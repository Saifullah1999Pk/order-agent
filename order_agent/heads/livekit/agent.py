"""JobAgent: a job on LiveKit (spec 011, plan "Key design points").

The agent's instructions are the job's (read at call start) and its tools are the job's tool specs, built at runtime
(tools.py). Its llm_node wraps LiveKit's default node: tool-call chunks pass through unchanged, and the text is cut
into sentences, each run through the call's speech filter (code-like text dropped, then phone numbers spelled, then
the job's spoken-text hook, then the "Okay." rewrite, then the job's once-only lines, then ``agent_spoke``;
controller/speech.py). Only what the filter keeps leaves the node, so a dropped sentence is neither spoken, shown on
the page, nor kept in the LLM context (contracts/job-interface.md guarantee 5). Each sentence ends its own TTS
segment (FlushSentinel), so it is synthesised as soon as it is complete, as the Pipecat head does.
"""

from __future__ import annotations

from collections.abc import AsyncIterable, AsyncIterator

from livekit import blingfire
from livekit.agents import Agent, ModelSettings, RunContext, llm
from livekit.agents.types import FlushSentinel

from order_agent.config import Settings
from order_agent.controller.session import CallSession
from order_agent.controller.speech import SpokenTextGuard
from order_agent.heads.livekit.tools import JobTools


class _Sentences:
    """Cuts streamed text into sentences, as LiveKit's own (blingfire) sentence tokenizer does; the last, possibly
    unfinished, sentence is held until more text comes or the stream ends."""

    def __init__(self) -> None:
        self._buf = ""

    def push(self, text: str) -> list[str]:
        self._buf += text
        if not self._buf.strip():
            return []
        _, offsets = blingfire.text_to_sentences_with_offsets(self._buf)
        if len(offsets) < 2:
            return []
        last_start = offsets[-1][0]
        done = [self._buf[a:b].strip() for a, b in offsets[:-1]]
        self._buf = self._buf[last_start:]
        return [s for s in done if s]

    def flush(self) -> list[str]:
        rest, self._buf = self._buf.strip(), ""
        if not rest:
            return []
        _, offsets = blingfire.text_to_sentences_with_offsets(rest)
        return [s for s in (rest[a:b].strip() for a, b in offsets) if s] or [rest]


class JobAgent(Agent):
    def __init__(self, call: CallSession, *, acknowledge: bool = True) -> None:
        self._call = call
        self._acknowledge = acknowledge
        self._job_tools = JobTools(call, on_call=self._on_tool_call)
        super().__init__(instructions=call.instructions, tools=list(self._job_tools.tools))
        self._job_tools.bind(self)
        job = call.job
        self._guard = SpokenTextGuard(once_lines=job.once_lines(), spoken_text=job.spoken_text,
                                      on_spoken=call.agent_spoke, rewrite=call.after_acknowledgement)
        self._step_calls: list[str] = []  # tool names the current generation step has asked for
        self._step_key: tuple[str, int] | None = None  # the step whose first tool call has been seen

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

    def _sync_tools(self, tools: list[llm.Tool]) -> None:
        """A step after a tool round sees tools the round added (update_tools only reaches the next turn)."""
        current = [t for t in self._job_tools.tools if isinstance(t, llm.Tool)]
        if {t.id for t in tools} != {t.id for t in current}:
            tools[:] = current

    # --- spoken text

    def llm_node(self, chat_ctx: llm.ChatContext, tools: list[llm.Tool], model_settings: ModelSettings):
        self._step_calls = []
        self._sync_tools(tools)
        return self.spoken_stream(Agent.default.llm_node(self, chat_ctx, tools, model_settings))

    async def spoken_stream(
        self, source: AsyncIterable[llm.ChatChunk | str | FlushSentinel]
    ) -> AsyncIterator[llm.ChatChunk | str | FlushSentinel]:
        """The LLM's stream with only the text the filter keeps, one sentence (and its end) at a time."""
        sentences = _Sentences()
        first = True
        async for chunk in source:
            if isinstance(chunk, str):
                content = chunk
            elif isinstance(chunk, llm.ChatChunk) and chunk.delta is not None and chunk.delta.content:
                content = chunk.delta.content
                if chunk.delta.tool_calls or chunk.delta.extra:  # keep the rest of the chunk (e.g. a signature)
                    yield chunk.model_copy(update={"delta": chunk.delta.model_copy(update={"content": None})})
            else:
                if isinstance(chunk, llm.ChatChunk) and chunk.delta is not None and chunk.delta.tool_calls:
                    self._step_calls += [c.name for c in chunk.delta.tool_calls]
                yield chunk  # tool calls, usage, provider extras and flushes pass through unchanged
                continue
            for sentence in sentences.push(content):
                async for out in self._speak(sentence, first):
                    first = False
                    yield out
        for sentence in sentences.flush():
            async for out in self._speak(sentence, first):
                first = False
                yield out

    async def _speak(self, sentence: str, first: bool) -> AsyncIterator[str | FlushSentinel]:
        kept = await self._guard(sentence, "sentence")
        if kept.strip():
            yield kept if first else f" {kept}"
            yield FlushSentinel()


def build_agent(call: CallSession, settings: Settings) -> JobAgent:
    """The call's agent; the "Okay." follows ORDER_AGENT_ACK as on the Pipecat head (on unless set to off)."""
    return JobAgent(call, acknowledge=settings.acknowledge == "on")
