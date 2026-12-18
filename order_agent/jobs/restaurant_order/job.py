"""RestaurantOrderJob: phone a restaurant as the customer and place a delivery order (spec 011).

Everything restaurant-specific that CallController held, moved here unchanged: the order session and its tool
dispatcher, the prompt, tool specs and nudge text, the "Okay." policy, the FR-009 same-turn repeat guard, the goodbye
lines and how each ends the call, and the report. The generic CallSession runs it.
"""

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime
from typing import Literal

from order_agent.controller.job import Job, OnceLine, Opening
from order_agent.controller.nudge import MENU_NUDGE_TEXT, NUDGE_TEXT
from order_agent.controller.toolspecs import ToolSpec
from order_agent.controller.tools import ToolOutcome
from order_agent.jobs.restaurant_order.acknowledge import Acknowledger
from order_agent.jobs.restaurant_order.dispatcher import ToolDispatcher
from order_agent.jobs.restaurant_order.hint import stt_hint
from order_agent.jobs.restaurant_order.lines import MISMATCH_END, NO_PRICES_END, ORDER_END, OVER_BUDGET_END, goodbye_lines
from order_agent.jobs.restaurant_order.prompt import build_system_prompt
from order_agent.jobs.restaurant_order.result import result_message
from order_agent.jobs.restaurant_order.toolspecs import PLAN_ORDER_SPEC, TOOL_SPECS
from order_agent.model.brief import OrderBrief
from order_agent.model.dishes import COMMON_DISHES
from order_agent.model.matching import normalise
from order_agent.model.report import CallReport, TranscriptLine, build_report
from order_agent.model.rules import OrderSession

OPENING_TEXT = "Nobody has spoken yet. Open the call: greet, say you'd like to place a delivery order."
# Spoken without the LLM when it fails for good mid-call (LiveKit head only); then the call is dropped.
UNAVAILABLE_LINE = "I'm sorry, I can't continue this call right now. I'll call back later. Goodbye."

SILENCE_LINE = "I can't hear you, so I'll end the call. I'll call back later. Goodbye."


class RestaurantOrderJob(Job):
    job_id = "restaurant_order"
    role: Literal["calling", "answering"] = "calling"
    opening = Opening(3.0, OPENING_TEXT)
    unavailable_line = UNAVAILABLE_LINE
    silence_line = SILENCE_LINE

    def __init__(self, brief: OrderBrief, menu_names: list[str] | None = None, *, now: datetime | None = None) -> None:
        now = now if now is not None else datetime.now()
        self.session = OrderSession(brief, now, listen=True, clock=datetime.now)  # spec 004: numbers must be ones the restaurant said
        self._hint = stt_hint(brief, menu_names)  # the call's brief and menu, as the voice head builds Whisper from
        self._dispatcher = ToolDispatcher(self.session)
        self._acknowledger = Acknowledger()
        self._turn_adds: set[tuple[frozenset[str], int]] | None = None  # None until the head reports a turn
        self._end_after_line: Callable[[str, str], bool] | None = None

    @property
    def brief(self) -> OrderBrief:
        """The session's brief: in menu mode an accepted plan replaces it, so read it here, never keep a copy."""
        return self.session.brief

    def bind(self, end_after_line: Callable[[str, str], bool]) -> None:
        self._end_after_line = end_after_line

    # --- words

    def instructions(self) -> str:
        return build_system_prompt(self.brief)

    def nudge_text(self) -> str:
        """The empty-turn nudge: in menu mode before a plan there is no order to state yet."""
        return MENU_NUDGE_TEXT if self.brief.menu_mode and not self.session.planned else NUDGE_TEXT

    def tool_specs(self) -> tuple[ToolSpec, ...]:
        """plan_order reaches the LLM only in menu mode; a fixed-list call keeps exactly the old tools."""
        return TOOL_SPECS + (PLAN_ORDER_SPEC,) if self.brief.menu_mode else TOOL_SPECS

    def stt_hint(self) -> str:
        return self._hint

    def key_terms(self) -> tuple[str, ...]:
        return COMMON_DISHES

    def spoken_text(self, sentence: str) -> str:
        """Menu mode: the over-budget goodbye is replaced by a question for other options until that was answered."""
        return self.session.allowed_to_say(sentence)

    def once_lines(self) -> tuple[OnceLine, ...]:
        return goodbye_lines(over_budget=self.over_budget_goodbye_said, mismatch=self.mismatch_goodbye_said,
                             order=self.order_goodbye_said, no_prices=self.no_prices_goodbye_said)

    # --- conversation events

    def heard(self, text: str) -> None:
        self._acknowledger.heard(text)
        self.session.hear(text)

    def speaking(self, text: str) -> None:
        if text.strip():
            self._acknowledger.agent_spoke()  # the "Okay." is decided while the sentence is still to be played

    def said(self, text: str, *, spoken: bool = True) -> None:
        if spoken:
            self.speaking(text)
        self.session.agent_said(text)

    def caller_turn_started(self) -> None:
        self._acknowledger.restaurant_spoke()
        if self._turn_adds is not None:
            self._turn_adds.clear()  # a new restaurant turn: the bot may add again (FR-009)

    def llm_turn_started(self) -> None:
        # Only arms the FR-009 guard. Pipecat reports a new assistant turn for EVERY generation (including the
        # re-run after tool results), so this cannot be the reset point: restaurant_spoke() is.
        if self._turn_adds is None:
            self._turn_adds = set()

    def acknowledgement(self, tools: list[str], call_over: bool) -> str | None:
        """A short "Okay." to say now, when the restaurant's turn starts with a tool call; at most once per turn."""
        return self._acknowledger.acknowledgement(tools, call_over=call_over)

    def after_acknowledgement(self, text: str) -> str:
        """The next sentence without a second "Okay," at its start."""
        return self._acknowledger.after(text)

    # --- tools

    async def dispatch(self, tool: str, arguments: Mapping | None) -> ToolOutcome:
        """Run one tool call. Never raises. A successful end_call carries its (outcome, reason) in ``end``."""
        repeat = self._same_turn_repeat(tool, arguments)
        if repeat is not None:
            return repeat
        outcome = await self._dispatcher.dispatch(tool, arguments)
        if tool == "add_item" and outcome.ok:
            key = self._add_key(arguments)
            if key is not None and self._turn_adds is not None:
                self._turn_adds.add(key)
        if tool == "end_call" and outcome.ended:
            arguments = arguments or {}
            outcome = replace(outcome, end=(arguments["outcome"], arguments["reason"]))
        return outcome

    @staticmethod
    def _add_key(arguments: Mapping | None) -> tuple[frozenset[str], int] | None:
        """(normalised item name, quantity) of an add_item call, or None if it cannot be read."""
        try:
            name, quantity = arguments["name"], arguments["quantity"]
            if isinstance(quantity, bool) or not isinstance(quantity, (int, float)) or int(quantity) != quantity or not isinstance(name, str):
                return None
            return normalise(name), int(quantity)
        except Exception:  # noqa: BLE001 - the dispatcher gives the normal refusal
            return None

    def _same_turn_repeat(self, tool: str, arguments: Mapping | None) -> ToolOutcome | None:
        """FR-009: refuse an add_item identical (same normalised item name and quantity) to one accepted since the restaurant last spoke."""
        if tool != "add_item" or self._turn_adds is None:
            return None
        key = self._add_key(arguments)
        if key is None or key not in self._turn_adds:
            return None
        held = next((i.name for i in self.session.items if normalise(i.name) == key[0]), arguments["name"])
        message = f"Refused: you already added {key[1]} x {held} since the restaurant last spoke. Add more only after the restaurant agrees to more."
        args = {k: arguments.get(k) for k in ("name", "quantity", "unit_price_pkr")}
        args["price_corrected"] = bool(arguments.get("price_corrected", False))
        self.session.record_refusal("add_item", args, message)
        return ToolOutcome(ok=False, message=message)

    # --- goodbye lines: said in full, each ends the call in code

    def over_budget_goodbye_said(self) -> None:
        """The agent has said the exact over-budget goodbye (spec 003 H2): code ends the call as not_ordered.

        Why: the LLM often never called end_call after it, so the restaurant's replies and empty-turn nudges
        re-ran it, it repeated the goodbye, and the call ran to max turns (20261129-160739). Ignored once
        the order is confirmed or the call has already ended.
        """
        self._end_after_goodbye_line(OVER_BUDGET_END)

    def mismatch_goodbye_said(self) -> None:
        """The agent has said the exact mismatch goodbye: the restaurant's total still did not match its own prices
        after itemising (audio run 20261130-140214 looped to max duration). Code ends the call as not_ordered."""
        self._end_after_goodbye_line(MISMATCH_END)

    def no_prices_goodbye_said(self) -> None:
        """Menu mode: the agent has said the exact goodbye for prices the restaurant could not make clear (a total
        only, a bundle, a garbled price), so no plan could be made. Code ends the call as not_ordered."""
        self._end_after_goodbye_line(NO_PRICES_END)

    def order_goodbye_said(self) -> bool:
        """The agent has said the exact closing line after a confirmed order (spec 009): code ends the call as ordered.

        Why: 69 of 80 ordered calls ended without the bot saying anything after confirming. Ignored unless the order
        is confirmed and the call is still on; returns False when ignored, so the speech filter lets it be said again."""
        return self._end_after_goodbye_line(ORDER_END, state="confirmed")

    def answerable_goodbye(self, outcome: str) -> bool:
        """Giving up may rest on a misheard price (live call 20261214-073542); a placed order is not reopened."""
        return outcome == "not_ordered" and self.session.state == "open"

    def _end_after_goodbye_line(self, end: tuple[str, str], state: str = "open") -> bool:
        if self.session.state != state or self._end_after_line is None:
            return False
        outcome, reason = end
        return self._end_after_line(outcome, reason)

    # --- report

    def build_report(
        self, outcome: str, reason: str, transcript: list[TranscriptLine], started_at: datetime, ended_at: datetime
    ) -> CallReport:
        return build_report(self.session, outcome, reason, transcript, started_at, ended_at)

    def dropped_reason(self) -> str:
        reason = "call ended without end_call"
        if self.session.state == "confirmed":
            reason += f" after the order was confirmed (total Rs {self.session.quoted_total_pkr:f})"
        return reason

    def result_message(self, report: CallReport) -> dict:
        """The LiveKit page's result card (the Pipecat page keeps its own card, heads/voice/hooks.py)."""
        return result_message(report, self.job_id)
