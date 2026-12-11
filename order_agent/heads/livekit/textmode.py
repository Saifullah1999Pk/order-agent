"""Text mode: one call of a job on LiveKit with no room, STT or TTS (spec 011, research R10, SC-001).

The job runs in an in-process AgentSession with only an LLM (LiveKit's unit-test mode), with the same JobAgent (its
spoken-text filter), the same event bridge (in text mode) and the same hooks as a live call, so the job, its tools and
its report are exercised as on a call. The caller's lines come in as text (``send``) and the agent's turns come out
one at a time (``next_turn``): a turn is everything one reply said, its tool rounds included, so a caller answers the
agent's whole turn rather than its "let me check" (as Pipecat's persona does). Fixed lines said with ``say()`` (the
"Okay.", the unavailable line) join the turn that follows them.

``conversation`` is the call in the format of Pipecat's conversation files (pipecat.evals.conversation): caller lines
as ``user``, what the agent said between two caller lines as one ``assistant`` message, and each tool call as a
``tool_call`` message before the turn it was made in. The eval harness (livekit_textsim.py) saves and judges it.

The call ends when the job hangs up (the report is written first) or when ``close`` is called (the caller left: the
job's call_dropped report unless one was written).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

from livekit.agents import AgentSession
from livekit.agents.voice import io
from loguru import logger

from order_agent.controller.session import CallSession
from order_agent.heads.livekit.agent import JobAgent
from order_agent.heads.livekit.bridge import SessionBridge
from order_agent.heads.livekit.hooks import LiveKitHooks
from order_agent.heads.livekit.session_factory import MAX_TOOL_STEPS


@dataclass
class BotTurn:
    """One reply of the agent: what it said (after the filter) and the tools it called, in order."""

    text: str
    tool_calls: list[tuple[str, dict]] = field(default_factory=list)


class _Said(io.TextOutput):
    """What the agent says, as the caller would hear it (the session's transcription output)."""

    def __init__(self) -> None:
        super().__init__(label="textmode", next_in_chain=None)
        self._parts: list[str] = []

    async def capture_text(self, text: str) -> None:
        self._parts.append(text)

    def flush(self) -> None:
        self._parts.append(" ")

    def take(self) -> str:
        said, self._parts = " ".join("".join(self._parts).split()), []
        return said


def _arguments(raw: Any) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        value = json.loads(raw or "{}")
    except ValueError:
        return {"raw": raw}
    return value if isinstance(value, dict) else {"raw": value}


class TextCall:
    def __init__(self, call: CallSession, llm: Any, *, acknowledge: bool = False,
                 max_tool_steps: int = MAX_TOOL_STEPS) -> None:
        self.call = call
        self._llm = llm
        self._acknowledge = acknowledge
        self._max_tool_steps = max_tool_steps
        self._session: AgentSession | None = None
        self._said = _Said()
        self._turns: asyncio.Queue[BotTurn | None] = asyncio.Queue()
        self._messages: list[dict] = []
        self._bot_said: list[str] = []  # the agent's current conversation turn
        self._turn_said: list[str] = []  # what it said since the last turn handed out
        self._turn_calls: list[tuple[str, dict]] = []
        self._closed = asyncio.Event()

    # --- lifecycle

    async def start(self) -> None:
        """Start the session and open the call (the job's opening timer starts, as when a caller joins)."""
        session = AgentSession(llm=self._llm, max_tool_steps=self._max_tool_steps, user_away_timeout=None)
        agent = JobAgent(self.call, acknowledge=self._acknowledge)
        hooks = LiveKitHooks(session, agent)
        bridge = SessionBridge(self.call, text_mode=True, hangup=hooks.hangup)
        bridge.attach(session)
        session.on("speech_created", self._on_speech_created)
        session.on("close", self._on_close)
        self.call.attach_hooks(hooks)
        self._session = session
        await session.start(agent)
        session.output.transcription = self._said
        bridge.channel_up()

    @property
    def session(self) -> AgentSession | None:
        return self._session

    @property
    def ended(self) -> bool:
        return self._closed.is_set()

    async def close(self) -> None:
        """The caller hangs up: the session closes (the bridge then writes call_dropped unless a report exists)."""
        if self._session is not None and not self.ended:
            await self._session.aclose()
        await asyncio.wait_for(self._closed.wait(), timeout=30)
        await self.call.drop()  # the bridge's own drop runs in the background; this one waits for the write
        self._end_bot_turn()

    # --- the conversation

    def send(self, line: str) -> None:
        """A caller line: the agent replies in the background; ``next_turn`` gives the reply."""
        if self._session is None or self.ended:
            return
        self._end_bot_turn()
        if line.strip():
            self._messages.append({"role": "user", "content": line.strip()})
        try:
            self._session.generate_reply(user_input=line)
        except RuntimeError:
            logger.exception("The caller's line could not be sent")

    async def next_turn(self, timeout: float) -> BotTurn | None:
        """The agent's next turn with words in it; None when the call has ended or nothing came within ``timeout``."""
        if self.ended and self._turns.empty():
            return None
        try:
            return await asyncio.wait_for(self._turns.get(), timeout)
        except asyncio.TimeoutError:
            return None

    @property
    def conversation(self) -> list[dict]:
        """The call so far in Pipecat's conversation-file format (the turn in progress included)."""
        pending = " ".join(self._bot_said)
        return list(self._messages) + ([{"role": "assistant", "content": pending}] if pending else [])

    def _end_bot_turn(self) -> None:
        text = " ".join(self._bot_said)
        self._bot_said.clear()
        if text:
            self._messages.append({"role": "assistant", "content": text})

    # --- session events

    def _on_speech_created(self, ev: Any) -> None:
        source = ev.source
        ev.speech_handle.add_done_callback(lambda handle: self._on_speech_done(handle, source))

    def _on_speech_done(self, handle: Any, source: str) -> None:
        if not getattr(handle, "scheduled", True):
            return  # never played
        calls = [(item.name, _arguments(item.arguments)) for item in handle.chat_items
                 if getattr(item, "type", None) == "function_call"]
        for name, arguments in calls:
            self._messages.append({"role": "tool_call", "name": name, "arguments": arguments, "cancelled": False})
        said = self._said.take()
        if said:
            self._bot_said.append(said)
            self._turn_said.append(said)
        self._turn_calls += calls
        if source == "say" and not self.ended:
            return  # a fixed line joins the reply that follows it
        text = " ".join(self._turn_said)
        if text:  # a reply with no words is not a turn (the job nudges the LLM)
            self._turns.put_nowait(BotTurn(text=text, tool_calls=self._turn_calls))
            self._turn_said, self._turn_calls = [], []

    def _on_close(self, _ev: Any) -> None:
        said = self._said.take()
        if said:
            self._bot_said.append(said)
        self._closed.set()
        self._turns.put_nowait(None)
