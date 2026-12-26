"""Log how long the caller waits for the agent on every turn, in the Pipecat head's format (spec 011, research R15).

LiveKit measures each turn itself: the agent's ChatMessage carries ``e2e_latency`` (the caller stopped speaking ->
the agent started speaking, the interval Pipecat's UserBotLatencyObserver measures), ``llm_node_ttft`` and
``tts_node_ttfb``; the caller's message carries ``end_of_turn_delay`` and ``transcription_delay``. One
``Turn latency:`` line per turn (read by heads/voice/latency.py's turn_latencies for both stacks) and one
``Turn latency part:`` line with the four stages (FR-009). A reply that answers no caller turn (the opening, a nudge)
has no e2e latency and logs nothing.

``First words after:`` is what the caller waits until they hear anything: from when they stopped speaking to when
the agent starts speaking, a short "Okay." said while the tools run included (e2e_latency counts only the model's
reply; 2026-12-27). Once per caller turn.

The LLM stage comes from the agent when it is given (JobAgent.llm_stage_secs: the first raw text token, from the
later of the node's start and the commit of the caller's line); LiveKit's llm_node_ttft would count the time a
preemptive run waits for the turn to be committed, which is endpointing, not the LLM.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from loguru import logger

LINE = "Turn latency: {:.2f}s"
PART_LINE = "Turn latency part: EOU {}, STT {}, LLM TTFT {}, TTS TTFB {}"
HEARD_LINE = "First words after: {:.2f}s"
PART_RE = re.compile(
    r"Turn latency part: EOU (?:([\d.]+)s|n/a), STT (?:([\d.]+)s|n/a), LLM TTFT (?:([\d.]+)s|n/a), "
    r"TTS TTFB (?:([\d.]+)s|n/a)"
)


def _secs(value: Any) -> str:
    return f"{value:.2f}s" if isinstance(value, (int, float)) else "n/a"


class LatencyLogger:
    """Pairs each agent reply with the caller turn it answers and logs the two lines."""

    def __init__(self, llm_stage: Callable[[str], float | None] | None = None) -> None:
        self._user_metrics: dict = {}
        self._user_id: str | None = None
        self._llm_stage = llm_stage
        self._stopped_at: float | None = None  # when the caller last stopped speaking, until the agent speaks

    def attach(self, session: Any) -> None:
        session.on("conversation_item_added", self._on_item)
        session.on("user_state_changed", self._on_user_state)
        session.on("agent_state_changed", self._on_agent_state)

    def _on_user_state(self, ev: Any) -> None:
        if ev.old_state == "speaking" and ev.new_state == "listening":
            self._stopped_at = ev.created_at
        elif ev.new_state == "speaking":
            self._stopped_at = None  # counted from their next stop

    def _on_agent_state(self, ev: Any) -> None:
        if ev.new_state == "speaking" and self._stopped_at is not None:
            logger.info(HEARD_LINE.format(ev.created_at - self._stopped_at))
            self._stopped_at = None

    def _on_item(self, ev: Any) -> None:
        item = ev.item
        if getattr(item, "type", None) != "message":
            return
        if item.role == "user":
            self._user_metrics = dict(item.metrics or {})
            self._user_id = item.id
            return
        if item.role != "assistant":
            return
        metrics = item.metrics or {}
        e2e = metrics.get("e2e_latency")
        if e2e is None:
            return
        user, self._user_metrics = self._user_metrics, {}
        user_id, self._user_id = self._user_id, None
        if self._llm_stage is not None:
            llm_secs = self._llm_stage(user_id) if user_id is not None else None
        else:
            llm_secs = metrics.get("llm_node_ttft")
        logger.info(LINE.format(e2e))
        logger.info(PART_LINE.format(_secs(user.get("end_of_turn_delay")), _secs(user.get("transcription_delay")),
                                     _secs(llm_secs), _secs(metrics.get("tts_node_ttfb"))))
