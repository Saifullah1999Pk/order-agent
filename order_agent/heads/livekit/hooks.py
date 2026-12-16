"""The LiveKit head's CallHooks: the two things only the channel can do, and the result card for the page
(spec 011, contracts/job-interface.md "Hooks a head provides", contracts/page-agent-messages.md, research R4).

inject: a developer message added to the agent's chat context, then one LLM run (as Pipecat's LLMRunFrame).
hangup: the job's result card to the page while it is still connected, then the session shut down after its queued
speech (the goodbye is still said), then the room deleted. Each step is attempted even if the one before failed.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Any

from loguru import logger

from order_agent.controller.session import CallSession
from order_agent.heads.livekit.hold import ReplyHold

RESULT_TOPIC = "order-agent.call_result"
DRAIN_TIMEOUT_SECS = 30.0  # a goodbye is a sentence or two; never hold the room open longer than this


class LiveKitHooks:
    def __init__(
        self,
        session: Any,
        agent: Any,
        *,
        send_result: Callable[[], Awaitable[object]] | None = None,
        delete_room: Callable[[], Awaitable[object]] | None = None,
        drain_timeout: float = DRAIN_TIMEOUT_SECS,
        opening_sound: Sequence[Any] | None = None,
    ) -> None:
        self._session = session
        self._agent = agent
        self._send_result = send_result
        self._delete_room = delete_room
        self._drain_timeout = drain_timeout
        self._closed = asyncio.Event()
        self._hung_up = False  # hangup runs once, however many endings ask for it
        session.on("close", lambda _ev: self._closed.set())
        self._caller_speech = getattr(getattr(session, "stt", None), "caller_speech", None)
        if self._caller_speech is None:  # text mode: nobody speaks over the goodbye, it ends the call at once
            self.goodbye_over = None
        self._opening_sound = opening_sound
        if opening_sound is None:  # the LLM opens the call
            self.say_line = None

    async def say_line(self, text: str) -> str:
        """The opening's line, whose sound was made beforehand. The LLM sees it in the conversation, and a caller may
        speak over it as over any other words of the agent."""

        async def sound() -> AsyncIterator[Any]:
            for frame in self._opening_sound:
                yield frame

        try:
            handle = self._session.say(text, audio=sound())
        except RuntimeError as exc:
            logger.debug(f"The opening was not said: the call is over ({exc})")
            return ""
        await handle.wait_for_playout()
        return " ".join(item.text_content or "" for item in handle.chat_items if item.type == "message")

    async def inject(self, text: str) -> None:
        ctx = self._agent.chat_ctx.copy()
        ctx.add_message(role="developer", content=text)
        await self._agent.update_chat_ctx(ctx)
        try:
            self._session.generate_reply()
        except RuntimeError as exc:
            if "is closing" not in str(exc) and "isn't running" not in str(exc):
                raise
            logger.debug(f"Nothing said: the call is over ({exc})")  # e.g. the opening timer as the caller leaves

    async def goodbye_over(self) -> None:
        """The agent has stopped speaking, and what the caller said over it has been recognised. Their words make a turn
        of their own, which decides whether the call ends (JobAgent.on_user_turn_completed); this is the end without
        any, or the bound when that turn never comes."""
        hold = ReplyHold(self._caller_speech)
        quiet, deadline = 0, time.monotonic() + self._drain_timeout
        while quiet < 3 and time.monotonic() < deadline:  # between two queued speeches there is a moment without one
            busy = self._session.current_speech is not None or self._session.agent_state in ("thinking", "speaking")
            quiet = 0 if busy else quiet + 1
            await asyncio.sleep(0.02)
        await hold.settled()

    async def hangup(self) -> None:
        if self._hung_up:
            return
        self._hung_up = True
        if self._send_result is not None:
            try:
                await self._send_result()
            except Exception:
                logger.exception("Could not send the call result; hanging up anyway")
        try:
            self._session.shutdown(drain=True)
            await asyncio.wait_for(self._closed.wait(), timeout=self._drain_timeout)
        except Exception:
            logger.exception("The agent session did not close cleanly; deleting the room anyway")
        if self._delete_room is not None:
            try:
                await self._delete_room()
            except Exception:
                logger.exception("Could not delete the room")


class ResultSender:
    """Sends the job's result card (job.result_message) to the page once, on its own text-stream topic, when the
    call has a report. send() never raises."""

    def __init__(self, participant: Any, call: CallSession) -> None:
        self._participant = participant  # the agent's local participant (send_text)
        self._call = call
        self.sent = False

    async def send(self) -> bool:
        if self.sent or self._call.report is None:
            return False
        try:
            card = self._call.job.result_message(self._call.report)
            await self._participant.send_text(json.dumps(card), topic=RESULT_TOPIC)
        except Exception:
            logger.exception("Could not send the call result to the page")
            return False
        self.sent = True
        return True
