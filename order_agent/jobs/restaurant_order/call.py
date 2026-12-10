"""CallController: the restaurant call with its old public API, now CallSession + RestaurantOrderJob (spec 011).

The heads and tests that build a CallController keep working; only where they import it from changed.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path

from order_agent.controller.session import CallHooks, CallSession, NudgeDecision
from order_agent.controller.tools import ToolOutcome
from order_agent.jobs.restaurant_order.job import RestaurantOrderJob
from order_agent.model.brief import OrderBrief
from order_agent.model.rules import OrderSession

__all__ = ["CallController", "CallHooks", "NudgeDecision", "ToolOutcome"]


class CallController(CallSession):
    job: RestaurantOrderJob

    def __init__(
        self,
        brief: OrderBrief,
        *,
        reports_dir: Path,
        now: datetime | None = None,
        hooks: CallHooks | None = None,
        opening_wait_secs: float = 3.0,
        nudge_delay_secs: float = 3.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        now = now if now is not None else datetime.now()
        super().__init__(RestaurantOrderJob(brief, now=now), reports_dir=reports_dir, now=now, hooks=hooks,
                         opening_wait_secs=opening_wait_secs, nudge_delay_secs=nudge_delay_secs, sleep=sleep)

    @property
    def session(self) -> OrderSession:
        return self.job.session

    @property
    def brief(self) -> OrderBrief:
        """The session's brief: in menu mode an accepted plan replaces it, so read it here, never keep a copy."""
        return self.job.brief

    def over_budget_goodbye_said(self) -> None:
        self.job.over_budget_goodbye_said()

    def mismatch_goodbye_said(self) -> None:
        self.job.mismatch_goodbye_said()

    def no_prices_goodbye_said(self) -> None:
        self.job.no_prices_goodbye_said()

    def order_goodbye_said(self) -> bool:
        return self.job.order_goodbye_said()
