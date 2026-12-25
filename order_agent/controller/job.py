"""The Job: what a call is for (spec 011, data-model.md "Job"). The generic CallSession runs any Job.

A job owns the words (instructions, tool specs, nudge and opening text, lines spoken at most once), checks every
tool call in its own code, and builds its report. The session owns the channel events, the timers, the transcript
and the end-of-call order. No framework imports here.

The optional members have defaults here, so a job that subclasses Job only writes what it needs. Members beyond
the data-model table (``said(spoken=)``, ``caller_turn_started``, ``llm_turn_started``, ``bind``) are the events
the restaurant job already listened to inside CallController; they keep its behaviour identical after the split.
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from order_agent.controller.tools import ToolOutcome
from order_agent.controller.toolspecs import ToolSpec
from order_agent.model.report import TranscriptLine


@dataclass(frozen=True)
class Opening:
    """If nobody speaks within ``wait_secs`` after the channel opens, ``text`` is injected (the agent speaks first).
    ``line``: the exact words, when there is nothing to think about; a head that can say them does so at once and leaves
    the LLM out of it."""

    wait_secs: float
    text: str
    line: str | None = None


@dataclass(frozen=True)
class OnceLine:
    """An exact line the agent says at most once, matched sentence by sentence. ``on_said`` runs once the whole line
    has been said; it returns False when the job ignores it, and then the line may be said (and reported) again."""

    text: str
    on_said: Callable[[], bool | None] | None = None


@dataclass(frozen=True)
class HandOver:
    """What is said while a head connects the caller with a person. The caller hears both lines."""

    wait: str  # to the caller, before anybody is asked
    introduction: str  # to the person, once they are there


# How a head that can do it reaches a person for a job: True once the two are connected and the agent has introduced the
# caller (the call then goes on without the agent), False when nobody was free. It decides who that is.
ReachPerson = Callable[[HandOver], Awaitable[bool]]


class Job(Protocol):
    job_id: str
    role: Literal["calling", "answering"]
    opening: Opening | None
    unavailable_line: str  # spoken without the LLM when the LLM fails for good mid-call

    def instructions(self) -> str: ...

    def tool_specs(self) -> tuple[ToolSpec, ...]: ...

    async def dispatch(self, tool: str, arguments: Mapping | None) -> ToolOutcome:
        """Check and run one tool call. Never raises; an unknown tool is a refusal. A successful ending sets
        ``ToolOutcome.end``."""
        ...

    def nudge_text(self) -> str: ...

    def heard(self, text: str) -> None:
        """A final line from the caller (the restaurant on a restaurant call)."""
        ...

    def said(self, text: str, *, spoken: bool = True) -> None:
        """A sentence the agent actually spoke (``spoken``), or the agent's whole turn as written to the transcript
        (``spoken=False``). On a head that knows what was played (LiveKit), only what was played, and always with
        ``spoken=False``: first as it is played, then in the whole turn."""
        ...

    def build_report(
        self, outcome: str, reason: str, transcript: list[TranscriptLine], started_at: datetime, ended_at: datetime
    ) -> Any:
        """The job's report (a pydantic model); the session writes it once."""
        ...

    def dropped_reason(self) -> str: ...

    def result_message(self, report: Any) -> dict: ...

    # --- optional members, with their defaults

    @property
    def max_call_secs(self) -> float | None:
        """At most this long from the channel's opening: then the session asks the agent for ``time_limit_line`` and
        ends the call as "time_limit" (spec 015). None, the default: no limit."""
        return None

    @property
    def time_limit_line(self) -> str:
        """Said when the call reaches ``max_call_secs``."""
        return self.unavailable_line

    @property
    def silence_line(self) -> str:
        """Said before hanging up on a line where nobody has spoken for a long time."""
        return self.unavailable_line

    def speaking(self, text: str) -> None:
        """A sentence is about to be spoken, and may still be cut off: no fact the caller must have heard may be
        taken from it (``said`` brings it once it was played)."""

    def spoken_text(self, sentence: str) -> str:
        """Per-job spoken-text hook after the generic filter; "" drops the sentence."""
        return sentence

    def once_lines(self) -> tuple[OnceLine, ...]:
        return ()

    def summary(self, report: Any) -> str | None:
        """The report's one-paragraph text summary; None (the default): the call report's standard summary, as the
        restaurant job's report is a CallReport. A job with its own report type returns its own."""
        return None

    def acknowledgement(self, tools: list[str], call_over: bool) -> str | None:
        return None

    def after_acknowledgement(self, text: str) -> str:
        return text

    def stt_hint(self) -> str | None:
        return None

    def key_terms(self) -> tuple[str, ...]:
        """Words a streaming recogniser is told to listen for besides the names in ``stt_hint`` (Deepgram's key
        terms, spec 013); they are not added to local Whisper's prompt."""
        return ()

    def caller_turn_started(self) -> None:
        """The caller's turn started (before their line is final)."""

    def llm_turn_started(self) -> None:
        """An LLM generation started (also each re-run after tool results)."""

    def answerable_goodbye(self, outcome: str) -> bool:
        """Whether a goodbye ending the call with ``outcome`` may be answered: when the caller speaks real words over it,
        the agent answers them instead of hanging up (at most once per call, on a head that hears them)."""
        return False

    def bind(self, end_after_line: Callable[[str, str], bool]) -> None:
        """Called once by the session: ``end_after_line(outcome, reason)`` ends the call after the line just said
        (False when the call has already ended or cannot be hung up)."""
