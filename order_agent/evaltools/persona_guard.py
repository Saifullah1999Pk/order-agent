"""Stop the simulated restaurant hanging up before the bot has said goodbye (eval harness only, not the bot).

Why: Pipecat's persona instruction says to call end_call "as soon as your goal is achieved", and the local
qwen3:8b persona sometimes decided that mid-order. In scored run 2 (20261202-151314) it hung up early in 3 of 11
calls (staff_asks_details, terse_staff, sold_out_substitute), so a third of the scenarios went untested. Those
calls were already labelled restaurant_error (spec 007), so this changes coverage, not how the bot is scored.

The guard refuses the persona's end_call while the bot's last line has no goodbye, at most MAX_REFUSALS times per
call; after that the hang-up goes through (and spec 007 labels it as before).
"""

from __future__ import annotations

import re

from loguru import logger
from collections.abc import Awaitable, Callable

MAX_REFUSALS = 2
KEEP_GOING = (
    "The call is not over: the customer has not finished ordering or said goodbye. Do not end the call. "
    "Reply to the customer's last words as the restaurant staff, then wait for them."
)
_GOODBYE = re.compile(r"\b(?:good\s*bye|bye)\b", re.I)


def bot_has_said_goodbye(messages: list[dict]) -> bool:
    """Whether the bot's (assistant's) last line in the conversation says goodbye."""
    last = next((str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "assistant"), "")
    return bool(_GOODBYE.search(last))


def guard_end_call(original: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
    """Wrap a driver's _on_end_call(self, params) so an early hang-up is refused (see the module docstring)."""

    async def guarded(self, params) -> None:
        observe = getattr(self, "_observe_new_events", None)
        if callable(observe):
            observe()  # read the bot's latest line into the conversation first
        refused = getattr(self, "_early_end_refusals", 0)
        messages = self._conversation.messages  # a property on Pipecat's EvalConversation (1.17)
        if callable(messages):
            messages = messages()
        if bot_has_said_goodbye(list(messages)) or refused >= MAX_REFUSALS:
            return await original(self, params)
        self._early_end_refusals = refused + 1
        from pipecat.frames.frames import FunctionCallResultProperties

        logger.warning(f"persona_guard: refused the simulated restaurant's end_call before the bot said goodbye ({refused + 1}/{MAX_REFUSALS})")
        # The persona replies now: with run_llm=False a hang-up turn that had no words left both sides waiting until the
        # silence limit (scored run 3, 20261202-160144 happy_path). At worst the persona speaks twice in a row.
        await params.result_callback({"status": "not ended", "message": KEEP_GOING}, properties=FunctionCallResultProperties(run_llm=True))

    guarded.__wrapped__ = original  # type: ignore[attr-defined]
    return guarded


def install() -> None:
    """Patch Pipecat's simulation driver once (idempotent)."""
    from pipecat.evals.simulation_driver import EvalSimulationDriver

    if not hasattr(EvalSimulationDriver._on_end_call, "__wrapped__"):
        EvalSimulationDriver._on_end_call = guard_end_call(EvalSimulationDriver._on_end_call)
