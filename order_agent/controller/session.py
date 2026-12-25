"""CallSession: one conversation, independent of the channel (voice, HTTP, tests) and of what the call is for.

A head feeds it events and tool calls, and supplies CallHooks for the things only the channel can
do (inject a developer message, hang up). The Job (controller/job.py) supplies the words, checks the
tool calls and builds the report. No Pipecat or web-framework imports here.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from loguru import logger

from order_agent.controller.farewell import is_farewell
from order_agent.controller.job import Job
from order_agent.controller.nudge import NUDGE_DELAY_SECS, NUDGE_TEXT, NudgeScheduler, NudgeTracker
from order_agent.controller.toolspecs import ToolSpec
from order_agent.controller.tools import END_CALL, ToolOutcome
from order_agent.model.report import TranscriptLine, write_report

__all__ = ["CallHooks", "CallSession", "NudgeDecision", "ToolOutcome"]


@dataclass(frozen=True)
class NudgeDecision:
    nudge: bool
    text: str = NUDGE_TEXT
    delay_secs: float = NUDGE_DELAY_SECS


class CallHooks(Protocol):
    async def inject(self, text: str) -> None: ...  # add a developer message and run the LLM

    async def hangup(self) -> None: ...  # end the channel (after the report is written)

    # Optional, on a head that knows what was played and hears the caller over it:
    # async def goodbye_over(self) -> None: the queued goodbye has played (or was cut off) and nothing the caller
    # said over it is still to be recognised
    # async def say_line(self, text: str) -> str: say the opening's exact line, without the LLM; what was played of it


TIME_LIMIT = "time_limit"
TIME_LIMIT_GRACE_SECS = 20.0  # after asking for the time-limit line: the call ends then even if it was never said


class CallSession:
    def __init__(
        self,
        job: Job,
        *,
        reports_dir: Path,
        now: datetime | None = None,
        hooks: CallHooks | None = None,
        opening_wait_secs: float | None = None,  # None: the job's Opening.wait_secs
        nudge_delay_secs: float = 3.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        now = now if now is not None else datetime.now()
        self.job = job
        self.reports_dir = reports_dir
        self.transcript: list[TranscriptLine] = []
        self.started_at = now
        self.report = None  # the job's report, once written
        self.report_path: Path | None = None
        if opening_wait_secs is None:
            opening_wait_secs = job.opening.wait_secs if job.opening is not None else 0.0
        self._hooks = hooks
        self._opening_wait_secs = opening_wait_secs
        self._nudge_delay_secs = nudge_delay_secs
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._nudges = NudgeTracker()
        self._opened = False
        self._restaurant_has_spoken = False
        self._ending: tuple[str, str] | None = None  # (outcome, reason) of a goodbye the caller may still answer
        self._ended_by: tuple[str, str] | None = None  # the same for a goodbye that ended the call for good
        self._ending_decided = asyncio.Event()
        self.goodbye_answered = False  # the caller has answered a goodbye: the next one ends the call
        self._opening = NudgeScheduler(self._fire_opening, delay=opening_wait_secs, sleep=sleep)
        self._nudge_scheduler = NudgeScheduler(self._fire_nudge, delay=nudge_delay_secs, sleep=sleep)
        limit = getattr(job, "max_call_secs", None)
        self._limit = NudgeScheduler(self._fire_time_limit, delay=limit, sleep=sleep) if limit else None
        job.bind(self.end_after_line)

    @property
    def instructions(self) -> str:
        return self.job.instructions()

    @property
    def nudge_text(self) -> str:
        return self.job.nudge_text()

    @property
    def opening_text(self) -> str | None:
        return self.job.opening.text if self.job.opening is not None else None

    def tool_specs(self) -> tuple[ToolSpec, ...]:
        return self.job.tool_specs()

    def add_line(self, role: Literal["agent", "restaurant"], text: str) -> None:
        self.transcript.append(TranscriptLine(role=role, text=text, at=datetime.now()))
        if role == "restaurant":
            self._restaurant_has_spoken = True
            self._opening.cancel()
            self.job.heard(text)
        else:
            self.job.said(text, spoken=False)

    def agent_spoke(self, text: str) -> None:
        """A sentence the agent actually said (after the speech filter): noted for spec 006, no transcript line."""
        self.job.said(text)

    def agent_speaking(self, text: str) -> None:
        """A sentence about to be spoken (after the speech filter), for a head that learns later what was really
        played: the caller may still cut it off, so no fact is taken from it (agent_played does that)."""
        self.job.speaking(text)

    def agent_played(self, text: str) -> None:
        """Words the caller could really hear: the facts they give count from now (live call 20261214-073014)."""
        self.job.said(text, spoken=False)

    def acknowledgement(self, tools: list[str]) -> str | None:
        """A short "Okay." to say now, when the restaurant's turn starts with a tool call; at most once per turn."""
        return self.job.acknowledgement(tools, call_over=self.finished)

    def after_acknowledgement(self, text: str) -> str:
        """The next sentence without a second "Okay," at its start."""
        return self.job.after_acknowledgement(text)

    def attach_hooks(self, hooks: CallHooks) -> None:
        """Late binding: the voice head builds the controller before the objects its hooks need."""
        if self._hooks is not None:
            raise RuntimeError("hooks are already attached")
        self._hooks = hooks

    @property
    def finished(self) -> bool:
        return self.report_path is not None

    async def finish(self, outcome: str, reason: str) -> Path:
        """Write the report once; later calls (even concurrent ones) return the same path."""
        async with self._lock:
            if self.report_path is None:
                report = self.job.build_report(outcome, reason, self.transcript, self.started_at, datetime.now())
                summary = self.job.summary(report)  # None: the report's standard summary (restaurant job)
                if summary is None:
                    self.report_path = write_report(report, self.reports_dir)
                else:
                    self.report_path = write_report(report, self.reports_dir, summary)
                self.report = report
                self._nudge_scheduler.cancel()  # nothing fires after the call ended
                self._opening.cancel()
                if self._limit is not None:
                    self._limit.cancel()
            return self.report_path

    async def drop(self) -> Path:
        """The call ended; write a call_dropped report unless one already exists."""
        self._nudge_scheduler.cancel()  # before the write, even if it fails: nothing fires into a dead call
        self._opening.cancel()
        if self._limit is not None:
            self._limit.cancel()
        if (ending := self._goodbye_ending()) is not None:  # the agent had said its goodbye
            return await self.finish(*ending)
        reason = self.job.dropped_reason()
        return await self.finish("call_dropped", reason)

    async def perform(
        self,
        tool: str,
        arguments: Mapping | None,
        reply: Callable[[ToolOutcome], Awaitable[None]] | None = None,
    ) -> ToolOutcome:
        """Run one tool call through the job. Never raises. A successful ending (``outcome.end``) also ends the call.

        Order on a successful end: reply to the LLM, write the report, hang up. Each step is
        attempted even if the one before failed (the failure is logged).

        An end_call while a goodbye line is ending the call is accepted without the job: refused, it made the agent start
        ordering again after its goodbye, and then hang up (review of 2026-12-14, I3).
        """
        if tool == END_CALL and (ending := self._goodbye_ending()) is not None:
            reason = arguments.get("reason") if isinstance(arguments, Mapping) else None
            outcome = ToolOutcome(ok=True, message=f"Call ended as {ending[0]}: {reason or ending[1]}", run_llm=False,
                                  ended=True, end=ending)
        else:
            outcome = await self.job.dispatch(tool, arguments)
        if outcome.end is not None:
            await self._end_call(outcome, reply)
        return outcome

    async def _end_call(
        self,
        outcome: ToolOutcome,
        reply: Callable[[ToolOutcome], Awaitable[None]] | None,
    ) -> None:
        if reply is not None:
            try:
                await reply(outcome)
            except Exception:
                logger.exception("Could not send the end_call result; ending the call anyway")
        try:
            path = await self.finish(*outcome.end)
            logger.info(f"Report written: {path}")
        except Exception:
            logger.exception("Could not write the report; the call will still end")
        self._nudge_scheduler.cancel()  # also when the report write failed
        self._opening.cancel()
        if self._limit is not None:
            self._limit.cancel()
        if self._hooks is not None:
            try:
                await self._hooks.hangup()
            except Exception:
                logger.exception("Hangup failed")

    def end_after_line(self, outcome: str, reason: str) -> bool:
        """A once-line that ends the call has just been said (the job decided it counts): write the report and hang
        up after it. False (ignored) when the call has already ended or there is nothing to hang up with.

        A goodbye the caller may answer (job.answerable_goodbye), on a head that can hear them over it, ends the call
        only once it has played and they said nothing but a goodbye of their own (caller_over_goodbye)."""
        if self.finished or self._hooks is None:
            return False
        goodbye_over = getattr(self._hooks, "goodbye_over", None)
        if goodbye_over is not None and not self.goodbye_answered and self.job.answerable_goodbye(outcome):
            if self._ending is None:
                self._ending = (outcome, reason)
                self._ending_decided.clear()
                self._goodbye_end = asyncio.ensure_future(self._end_unless_answered(goodbye_over))
            return True
        self._ended_by = (outcome, reason)
        self._goodbye_end = asyncio.ensure_future(self._end_after_goodbye(reason, outcome))
        return True

    def _goodbye_ending(self) -> tuple[str, str] | None:
        """The (outcome, reason) of the goodbye line that is ending the call, or has. One the caller may answer no longer
        counts once the job says otherwise (the order was confirmed meanwhile)."""
        if self._ending is not None and not self.finished and not self.job.answerable_goodbye(self._ending[0]):
            self._ending = None
        return self._ended_by or self._ending

    async def _end_unless_answered(self, goodbye_over: Callable[[], Awaitable[None]]) -> None:
        over, decided = asyncio.ensure_future(goodbye_over()), asyncio.ensure_future(self._ending_decided.wait())
        await asyncio.wait({over, decided}, return_when=asyncio.FIRST_COMPLETED)
        for task in (over, decided):
            task.cancel()
        await asyncio.gather(over, decided, return_exceptions=True)
        if (ending := self._goodbye_ending()) is not None:
            outcome, reason = ending
            await self._end_after_goodbye(reason, outcome)

    def caller_over_goodbye(self, text: str, more_coming: bool = False) -> bool:
        """The caller's line while a goodbye is ending the call. True: only a goodbye of their own, so the call ends now
        and needs no reply; with ``more_coming`` (they are still speaking) it ends only if nothing else follows (the
        head's goodbye_over waits for that). False: the agent answers them, and the call goes on (or no goodbye was
        ending it)."""
        if self._ending is None or self._goodbye_ending() is None:
            return False
        if is_farewell(text):
            if not more_coming:
                self._ending_decided.set()
            return True
        logger.info("The caller spoke over the goodbye; the call goes on")
        self._ending = None
        self.goodbye_answered = True
        self._ending_decided.set()
        return False

    def end_call_cut_off(self) -> None:
        """The caller spoke over a goodbye in the agent's own words, before its end_call ran: that was the one time the
        agent answers them. A goodbye line that is ending the call is decided by the caller's words instead."""
        if self._ending is None:
            self.goodbye_answered = True

    async def _end_after_goodbye(self, reason: str, outcome: str) -> None:
        try:
            await self.finish(outcome, reason)
        except Exception:
            logger.exception("Could not write the report; the call will still end")
        self._nudge_scheduler.cancel()
        self._opening.cancel()
        try:
            await self._hooks.hangup()  # pushed after the queued goodbye, so it is still spoken
        except Exception:
            logger.exception("Hangup failed")

    # --- conversation events

    def restaurant_spoke(self, text: str | None = None) -> None:
        """The restaurant's turn started: reset the nudge flags, cancel a pending nudge."""
        self.job.caller_turn_started()
        if not self._opens_with_line:  # a line that is said at once waits for words, not for noise
            self._restaurant_has_spoken = True
            self._opening.cancel()
        self._nudges.on_user_turn_started()
        self._nudge_scheduler.cancel()
        if text is not None:
            self.add_line("restaurant", text)

    def llm_turn_started(self) -> None:
        self.job.llm_turn_started()
        self._nudges.on_llm_run_started()
        self._nudge_scheduler.cancel()

    def function_calls_started(self) -> None:
        self._nudges.on_function_call()

    def llm_turn_ended(self, content: str, interrupted: bool = False) -> NudgeDecision:
        """The agent's turn ended. Returns whether the LLM is to be nudged (and schedules it)."""
        if content.strip():
            self.add_line("agent", content)
        nudge = self._nudges.on_assistant_turn(content, interrupted=interrupted)
        if nudge:
            logger.warning("Empty assistant turn, nudging the LLM")
            if self._hooks is not None and not self.finished:
                self._nudge_scheduler.schedule()
        return NudgeDecision(nudge=nudge, text=self.nudge_text, delay_secs=self._nudge_delay_secs)

    async def _fire_nudge(self) -> None:
        # Runs after a pause so the nudge does not land in the same per-minute quota window.
        # The hooks are read now, not at construction, so late attachment loses nothing.
        if self._hooks is not None and not self.finished:
            await self._hooks.inject(self.nudge_text)  # read now: a plan made meanwhile changes it

    @property
    def _opens_with_line(self) -> bool:
        opening = self.job.opening
        return opening is not None and opening.line is not None and getattr(self._hooks, "say_line", None) is not None

    def channel_opened(self) -> None:
        """Start the opening timer: if nobody speaks first, the agent opens the call."""
        if self._opened or self._hooks is None:
            return
        self._opened = True
        if self.job.opening is not None:  # a job without an opening never speaks before the caller
            self._opening.schedule()
        if self._limit is not None:
            self._limit.schedule()

    async def _fire_time_limit(self) -> None:
        """The call has lasted the job's max_call_secs: the agent is asked for the job's time-limit line (a once-line of
        the job may end the call through it), and the call ends as "time_limit" after a grace in any case."""
        self._limit = None  # this task ends the call: finish() must not cancel it
        if self._hooks is None or self.finished:
            return
        secs = getattr(self.job, "max_call_secs", None) or 0.0
        line = getattr(self.job, "time_limit_line", self.job.unavailable_line)
        reason = f"the call reached its limit of {secs:g} s"
        logger.info(f"Call limit reached ({secs:g} s): asking for the time-limit line")
        try:
            await self._hooks.inject(f'The call has reached its time limit. Say exactly: "{line}" '
                                     "Say nothing else and call no tool.")
        except Exception:
            logger.exception("Could not ask for the time-limit line; ending the call")
        await self._sleep(TIME_LIMIT_GRACE_SECS)
        if not self.finished:
            await self._end_call(ToolOutcome(ok=True, message=reason, run_llm=False, ended=True,
                                             end=(TIME_LIMIT, reason)), None)

    async def _fire_opening(self) -> None:
        if self._hooks is None or self.finished or self._restaurant_has_spoken or self.job.opening is None:
            return  # the normal turn flow answers them
        if self._opens_with_line:
            if played := await self._hooks.say_line(self.job.opening.line):
                self.add_line("agent", played)
            return
        await self._hooks.inject(self.opening_text)
