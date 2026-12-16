"""The restaurant job's goodbye lines: each is spoken at most once, and each ends the call in code once said in full.

Moved from controller/speech.py (which lines, in which matching order) and controller/session.py (the outcome and
reason each one ends the call with), spec 011. The lines themselves stay in the rules engine, which hands them to the
agent in its tool results.
"""

from collections.abc import Callable

from order_agent.controller import speech
from order_agent.controller.job import OnceLine
from order_agent.model.rules import MISMATCH_GOODBYE, NO_PRICES_GOODBYE, ORDER_GOODBYE, OVER_BUDGET_GOODBYE

# (outcome, reason) each goodbye line ends the call with; the order state it needs is in RestaurantOrderJob.
OVER_BUDGET_END = ("not_ordered", "over budget: the agent told the restaurant it would not order")
MISMATCH_END = ("not_ordered", "the restaurant's total did not match its own prices: the agent told the restaurant it would not order")
NO_PRICES_END = ("not_ordered", "no clear prices: the agent told the restaurant it would not order")
ORDER_END = ("ordered", "order placed: the agent said yes and goodbye")  # spec 009


def goodbye_lines(
    over_budget: Callable[[], bool | None] | None = None,
    mismatch: Callable[[], bool | None] | None = None,
    order: Callable[[], bool | None] | None = None,
    no_prices: Callable[[], bool | None] | None = None,
) -> tuple[OnceLine, ...]:
    """The four goodbye lines in their matching order, each with the callback run once it has been said in full."""
    return (OnceLine(OVER_BUDGET_GOODBYE, over_budget), OnceLine(MISMATCH_GOODBYE, mismatch),
            OnceLine(ORDER_GOODBYE, order), OnceLine(NO_PRICES_GOODBYE, no_prices))


class SpokenTextGuard(speech.SpokenTextGuard):
    """The speech filter with the restaurant's goodbye lines, keeping its old keyword arguments (one callback per
    goodbye line), so callers that built it that way only change where they import it from."""

    def __init__(
        self,
        on_goodbye: Callable[[], None] | None = None,
        on_spoken: Callable[[str], None] | None = None,
        on_mismatch_goodbye: Callable[[], None] | None = None,
        on_order_goodbye: Callable[[], None] | None = None,
        rewrite: Callable[[str], str] | None = None,
        on_no_prices_goodbye: Callable[[], None] | None = None,
        spoken_text: Callable[[str], str] | None = None,
    ) -> None:
        super().__init__(goodbye_lines(over_budget=on_goodbye, mismatch=on_mismatch_goodbye, order=on_order_goodbye,
                                       no_prices=on_no_prices_goodbye), spoken_text=spoken_text, on_spoken=on_spoken,
                         rewrite=rewrite)
