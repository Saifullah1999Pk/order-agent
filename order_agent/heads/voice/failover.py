"""A backup LLM for the voice bot: when Gemini fails mid-call, the call goes on with Groq.

google-genai already retries a 429/503 twice (llm_http_options). A request that still fails means the daily
quota is spent or the model is down for longer than a phone call can wait, so the service gives up for the
rest of the call: Pipecat's failover switcher (ServiceSwitcherStrategyFailover) then moves to the next LLM,
and `rerun_after_switch` makes the backup answer the line that went unanswered.
"""

import re

from loguru import logger
from pipecat.frames.frames import LLMRunFrame
from pipecat.utils.errors import ErrorCategory

# One malformed tool call that the provider's server rejected (Groq: 400 tool_use_failed). The reply was bad, the
# service is fine: the empty turn is nudged and the model tries again (live 2026-12-04, add_item without quantity).
_BAD_REPLY = re.compile(r"tool call validation failed|tool_use_failed|failed to call a function", re.I)


class GivesUpOnFailure:
    """Mixin for an LLM service: any failed request, except one caused by our own tool code or one malformed
    reply, leaves the service unusable for the rest of the call (it has already retried by then)."""

    async def push_error(self, error_msg, exception=None, fatal=False, category=None, force_treat_as_permanent=False):
        if _BAD_REPLY.search(f"{error_msg} {exception or ''}"):
            category = ErrorCategory.APPLICATION  # not the service's health: keep it usable
        if category is not ErrorCategory.APPLICATION:
            force_treat_as_permanent = True
        await super().push_error(
            error_msg, exception=exception, fatal=fatal, category=category, force_treat_as_permanent=force_treat_as_permanent
        )


def rerun_after_switch(worker):
    """An `on_service_switched` handler: run the LLM again so the backup answers the restaurant's last line."""

    async def handler(_strategy, service) -> None:
        logger.warning(f"Bot LLM failed over to {getattr(service, 'name', service)}; answering the last line again")
        await worker.queue_frames([LLMRunFrame()])

    return handler


def attach_failover(llm, worker) -> None:
    """On a failover switcher (build_bot_llm with a backup), answer the unanswered line after a switch."""
    strategy = getattr(llm, "strategy", None)
    if strategy is not None:
        strategy.add_event_handler("on_service_switched", rerun_after_switch(worker))


def member_llms(llm) -> list:
    """The LLM services that may answer: each one in a switcher, or the single service."""
    return list(getattr(llm, "llms", None) or [llm])
