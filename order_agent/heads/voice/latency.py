"""Log how long the restaurant waits for the bot on every turn, with a per-stage breakdown (2026-12-04).

Why (research: per-stage latency budgets, Picovoice/Twilio guides): the mentor's POC targets about 1.5 s from the
caller stopping to the agent speaking. Pipecat's UserBotLatencyObserver measures exactly that interval each turn and,
with metrics on, says which stage took how long. The lines go to the bot log in a fixed format so a run can be
summarised afterwards (`turn_latencies`).
"""

from __future__ import annotations

import re
import statistics

from loguru import logger
from pipecat.observers.user_bot_latency_observer import UserBotLatencyObserver

LINE = "Turn latency: {:.2f}s"
_LINE_RE = re.compile(r"Turn latency: ([\d.]+)s")


def latency_observer() -> UserBotLatencyObserver:
    """The observer, with handlers that log each turn's latency and its breakdown."""
    observer = UserBotLatencyObserver()

    @observer.event_handler("on_latency_measured")
    async def _measured(_observer, latency_seconds: float):
        logger.info(LINE.format(latency_seconds))

    @observer.event_handler("on_latency_breakdown")
    async def _breakdown(_observer, breakdown):
        lines = getattr(breakdown, "turn_contribution_lines", None)
        if callable(lines):
            for line in lines():
                logger.debug(f"Turn latency part: {line}")

    return observer


def turn_latencies(bot_log: str) -> list[float]:
    """Every turn latency logged in a bot log, in seconds."""
    return [float(m.group(1)) for m in _LINE_RE.finditer(bot_log)]


def summary(latencies: list[float]) -> str:
    """'median 2.31 s, p90 3.10 s, worst 3.40 s over 7 turns' (or 'no turns measured')."""
    if not latencies:
        return "no turns measured"
    ordered = sorted(latencies)
    p90 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.9))]
    return f"median {statistics.median(ordered):.2f} s, p90 {p90:.2f} s, worst {ordered[-1]:.2f} s over {len(ordered)} turns"
