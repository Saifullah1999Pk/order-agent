"""Maps each LiveKit AgentSession event to one CallSession call (spec 011, contracts/job-interface.md, research
R4/R5). No conversation state and no decisions live here: the session and the job decide.

An agent generation ends when its speech handle is done. The handle's chat items are rebuilt into one call per
generation step (the text before each tool round, then the final text), so the session sees the same turns as on
Pipecat, where every LLM run is its own assistant turn: a tool-only step followed by an empty follow-up is nudged on
both stacks. Each assistant message is also reported as soon as LiveKit adds it (``agent_played``): it holds only the
words that were played, so a fact the agent was cut off before saying (its address, live call 20261214-073014) does
not count, and the next step's tool calls already see the ones it did say. The final text is LiveKit's assistant message, already cut to what was played when the caller
interrupted (``interrupted=True``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from livekit.agents import llm
from loguru import logger

from order_agent.controller.session import CallSession
from order_agent.heads.livekit.sentences import sentences


@dataclass
class _Step:
    text: str = ""
    tools: bool = False
    replies: bool = False  # a tool output asked for an LLM reply
    interrupted: bool = False


def _generation_id(item: Any) -> str:
    """The LLM generation an item belongs to: an assistant message's id is the generation's, a function call's
    is ``<generation>/fnc_<n>`` (livekit-agents voice/generation.py, voice/agent_activity.py)."""
    return item.id.split("/fnc_")[0]


def generation_steps(items: list[Any], interrupted: bool) -> list[_Step]:
    """One step per LLM generation of a speech handle, in order; an empty follow-up after a tool round that asked
    for a reply (it leaves no chat item) is a step too, unless the turn was interrupted."""
    steps: dict[str, _Step] = {}
    current: _Step | None = None
    for item in items:
        if item.type == "function_call":
            current = steps.setdefault(_generation_id(item), _Step())
            current.tools = True
        elif item.type == "function_call_output":
            if current is not None:
                current.replies |= item.reply_required
        elif item.type == "message" and item.role == "assistant":
            step = steps.setdefault(_generation_id(item), _Step())
            step.text = item.text_content or ""
            step.interrupted = item.interrupted
    ordered = list(steps.values())
    if not ordered:
        ordered = [_Step()]  # an empty reply
    elif ordered[-1].tools and ordered[-1].replies and not interrupted:
        ordered.append(_Step())  # the reply to the tool results said nothing
    ordered[-1].interrupted = ordered[-1].interrupted or interrupted
    return ordered


class SessionBridge:
    """Translates one AgentSession's events for one CallSession.

    ``text_mode``: no audio, so no caller speaking state; a caller turn starts with each caller line.
    ``hangup``: the call's hang-up, used after the job's unavailable line when the LLM has failed for good.
    """

    def __init__(self, call: CallSession, *, text_mode: bool = False,
                 hangup: Callable[[], Awaitable[None]] | None = None) -> None:
        self._call = call
        self._text_mode = text_mode
        self._hangup = hangup
        self._session: Any = None
        self._tasks: set[asyncio.Task] = set()
        self._unavailable = False
        self.away: Callable[[], bool] = lambda: False  # the agent is out of the conversation (JobAgent)
        self.answered = True  # False: a phone that still rings; its session ends without a report

    def attach(self, session: Any) -> None:
        self._session = session
        session.on("user_state_changed", self._on_user_state)
        session.on("conversation_item_added", self._on_item)
        session.on("agent_state_changed", self._on_agent_state)
        session.on("speech_created", self._on_speech_created)
        session.on("function_tools_executed", self._on_tools_executed)
        session.on("error", self._on_error)
        session.on("close", self._on_close)

    def channel_up(self) -> None:
        """The session has started and the caller has joined."""
        self._call.channel_opened()

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # --- caller

    def _on_user_state(self, ev: Any) -> None:
        if ev.new_state == "speaking":
            self._call.restaurant_spoke()

    def _on_item(self, ev: Any) -> None:
        item = ev.item
        if getattr(item, "type", None) == "message" and item.role == "assistant":
            for sentence in sentences(item.text_content or ""):  # what was played, also when the caller cut it off
                self._call.agent_played(sentence)
            return
        if getattr(item, "type", None) != "message" or item.role != "user":
            return
        content = item.text_content or ""
        if self._text_mode:
            self._call.restaurant_spoke()
        logger.info(f"Transcript restaurant: {content}")
        self._call.add_line("restaurant", content)

    # --- agent

    def _on_agent_state(self, ev: Any) -> None:
        if ev.new_state == "thinking":
            self._call.llm_turn_started()

    def _on_tools_executed(self, _ev: Any) -> None:
        """A tool round finished: the next generation step starts now. Reported live (not when the speech is done),
        so a caller who speaks during that step counts as having spoken since it started."""
        self._call.llm_turn_started()

    def _on_speech_created(self, ev: Any) -> None:
        if ev.source == "generate_reply":  # say() is a fixed line (the "Okay.", the unavailable line), not the LLM
            ev.speech_handle.add_done_callback(self._on_generation_done)

    def _on_generation_done(self, handle: Any) -> None:
        if not getattr(handle, "scheduled", True):
            return  # a preemptive generation LiveKit discarded: never spoken, not a turn
        steps = generation_steps(list(handle.chat_items), bool(handle.interrupted))
        for step in steps:  # each step's start was reported live (thinking, then function_tools_executed)
            if step.tools:
                self._call.function_calls_started()
            logger.info(f"Transcript agent: {step.text}")
            self._call.llm_turn_ended(step.text, step.interrupted)

    # --- errors and the end of the channel

    def _on_error(self, ev: Any) -> None:
        error = ev.error
        if self.away():
            logger.warning(f"An error while the agent is out of the conversation: {type(error).__name__}")
            return
        if isinstance(error, llm.LLMError) and not error.recoverable and not self._unavailable:
            self._unavailable = True
            logger.error(f"The LLM failed for good; saying the unavailable line and ending the call: {error.error!r}")
            self._spawn(self._say_unavailable())

    async def _say_unavailable(self) -> None:
        line = self._call.job.unavailable_line
        try:
            self._session.say(line, add_to_chat_ctx=False, allow_interruptions=False)
            self._call.add_line("agent", line)
        except Exception:
            logger.exception("Could not say the unavailable line")
        try:
            await self._call.drop()
        except Exception:
            logger.exception("Could not write the call_dropped report")
        if self._hangup is not None:
            try:
                await self._hangup()  # after the queued line has been said
            except Exception:
                logger.exception("Hangup failed")

    def _on_close(self, ev: Any) -> None:
        logger.info(f"Agent session closed ({getattr(ev, 'reason', '')})")
        if self.answered:
            self._spawn(self._call.drop())
