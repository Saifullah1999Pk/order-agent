"""Log how long the caller waits for the agent on every turn, in the Pipecat head's format (spec 011, research R15).

LiveKit measures each turn itself: the agent's ChatMessage carries ``e2e_latency`` (the caller stopped speaking ->
the agent started speaking, the interval Pipecat's UserBotLatencyObserver measures), ``llm_node_ttft`` and
``tts_node_ttfb``; the caller's message carries ``end_of_turn_delay`` and ``transcription_delay``. One
``Turn latency:`` line per turn (read by heads/voice/latency.py's turn_latencies for both stacks) and one
``Turn latency part:`` line with the four stages (FR-009). A reply that answers no caller turn (the opening, a nudge)
has no e2e latency and logs nothing.

On this head the LLM stage is measured at our llm_node, which passes text on a whole sentence at a time, so it is
the time to the first spoken sentence rather than to the first token.
"""

from __future__ import annotations

import re
from typing import Any

from loguru import logger

LINE = "Turn latency: {:.2f}s"
PART_LINE = "Turn latency part: EOU {}, STT {}, LLM TTFT {}, TTS TTFB {}"
PART_RE = re.compile(
    r"Turn latency part: EOU (?:([\d.]+)s|n/a), STT (?:([\d.]+)s|n/a), LLM TTFT (?:([\d.]+)s|n/a), "
    r"TTS TTFB (?:([\d.]+)s|n/a)"
)


def _secs(value: Any) -> str:
    return f"{value:.2f}s" if isinstance(value, (int, float)) else "n/a"


class LatencyLogger:
    """Pairs each agent reply with the caller turn it answers and logs the two lines."""

    def __init__(self) -> None:
        self._user_metrics: dict = {}

    def attach(self, session: Any) -> None:
        session.on("conversation_item_added", self._on_item)

    def _on_item(self, ev: Any) -> None:
        item = ev.item
        if getattr(item, "type", None) != "message":
            return
        if item.role == "user":
            self._user_metrics = dict(item.metrics or {})
            return
        if item.role != "assistant":
            return
        metrics = item.metrics or {}
        e2e = metrics.get("e2e_latency")
        if e2e is None:
            return
        user, self._user_metrics = self._user_metrics, {}
        logger.info(LINE.format(e2e))
        logger.info(PART_LINE.format(_secs(user.get("end_of_turn_delay")), _secs(user.get("transcription_delay")),
                                     _secs(metrics.get("llm_node_ttft")), _secs(metrics.get("tts_node_ttfb"))))
