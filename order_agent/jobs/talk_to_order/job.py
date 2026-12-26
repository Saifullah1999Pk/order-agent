"""TalkToOrderJob (spec 015): a customer on a shop's website presses "Talk to order" and says what they want; the
agent checks it against the shop's catalogue, reads it back, and after a clear yes puts it in the website's cart.

The job combines the capabilities its package lists (FR-016: ``catalog`` and ``ordering``) and keeps the rules about
the whole call: what may be said (guard.py: ``menu-prices``, ``no-discounts``, ``tell-the-truth-about-the-cart``),
``open-hours`` (no order is taken while the shop is closed, in its own time zone) and ``call-limit`` (``max_call_secs``:
the session ends the call with ``time_limit_line``). It refuses to start when an ``enforced`` policy of the package is
checked by nobody (FR-013), and puts every ``guidance`` rule in the instructions (FR-003).

The agent speaks first. The customer ends the call: after their goodbye, or once the order has been sent, the agent
says the closing line and calls end_call; the closing line also ends the call in code, as the help line's does, and an
end_call before it is refused once with the line to say.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from order_agent.controller.job import Job, OnceLine, Opening
from order_agent.controller.tools import END_CALL, ToolOutcome
from order_agent.controller.toolspecs import ToolSpec
from order_agent.jobs.capabilities.base import Capability, OrderConnector, SubmitResult
from order_agent.jobs.capabilities.catalog import CatalogCapability
from order_agent.jobs.capabilities.ordering import OrderingCapability
from order_agent.jobs.help_line.tools import is_agents_goodbye, says_goodbye
from order_agent.jobs.talk_to_order.guard import SpeechGuard
from order_agent.jobs.talk_to_order.report import (DROPPED, NO_ORDER, ORDERED, OUTCOMES, TIME_LIMIT, UNCONFIRMED,
                                                   RefusedCall,
                                                   ReportLine, TalkToOrderReport, customer_transcript, result_message,
                                                   summarise)
from order_agent.model.report import TranscriptLine
from order_agent.model.vertical import Vertical

JOB_ID = "talk_to_order"
JOB_ENFORCES = frozenset({"menu-prices", "no-discounts", "open-hours", "call-limit", "tell-the-truth-about-the-cart"})
CURRENCY_WORDS = {"PKR": "rupees", "INR": "rupees", "USD": "dollars", "GBP": "pounds", "EUR": "euros"}

GREETING = "Hi, I'm {name}'s automated assistant. What would you like?"
CLOSED_GREETING = "Hi, I'm {name}'s automated assistant. We're closed right now; we open at {opens}."
OPENING_TEXT = 'The customer has pressed "Talk to order" and waits for you. Say exactly: "{line}"'
CLOSING_LINE = "Thank you for calling {name}. Goodbye!"
TIME_LIMIT_LINE = "I'm sorry, this call has reached its {minutes} minute limit, so I have to end it now. Please try again."
UNAVAILABLE_LINE = "I'm sorry, I can't take orders right now. Please order on the website. Goodbye."
SILENCE_LINE = "I can't hear you, so I'll end the call. Goodbye."
NUDGE_TEXT = "Your last turn said nothing out loud. Answer the customer now in one or two short sentences."
ORDER_TOOLS = frozenset({"set_item", "read_back", "submit_order"})
ACK_TOOLS = ORDER_TOOLS  # a turn that starts with one of these gets a short "Okay." while they run
ACK_WORD = "Okay."
_LEADING = re.compile(r"^\s*(?:okay|ok|alright|all\s+right|sure)\s*[,.!]\s*", re.I)
_FILLER_ONLY = re.compile(r"\s*(?:okay|ok|alright|all\s+right|sure)\s*[.!]?\s*", re.I)

END_CALL_SPEC = ToolSpec(
    name=END_CALL,
    description=("End the call. Only after the customer has said goodbye, or after the order was sent and they need "
                 "nothing else: say the closing line out loud first, then call end_call."),
    properties={"reason": {"type": "string", "description": "Why the call ends, in a few words"}},
    required=["reason"],
)

PROMPT = """You are {name}'s automated assistant on its website. The customer pressed "Talk to order" and speaks to \
you. You help them choose from the menu and put their order in the website's cart; they check out on the website.

{status}

How you speak:
- One or two short, plain sentences at a time. No lists, symbols or markdown.
- Say amounts in {currency_words}: "1450 {currency}" is said "1450 {currency_words}".
- Never offer a discount, a deal or anything free: none exist.
- The call lasts at most {minutes} minutes.

The shop's rules:
{guidance}

{capabilities}

Ending the call:
- The customer ends the call. When they say goodbye, or once the order was sent and they need nothing else, say \
exactly: "{closing}" Always say it out loud before you call end_call."""


def _hhmm(moment: Any) -> str:
    return moment.strftime("%H:%M")


def _number(amount: Decimal) -> str:
    return f"{amount.normalize():f}"


CapabilityFactory = Callable[[Vertical, OrderConnector], Capability]
CAPABILITIES: dict[str, CapabilityFactory] = {
    "catalog": lambda shop, _connector: CatalogCapability(shop.catalogue, max_toppings=shop.policies.limits.max_toppings),
    "ordering": lambda shop, connector: OrderingCapability(shop.catalogue, shop.policies.limits, connector),
}


class TalkToOrderJob(Job):
    job_id = JOB_ID
    role: Literal["calling", "answering"] = "answering"
    unavailable_line = UNAVAILABLE_LINE
    silence_line = SILENCE_LINE

    def __init__(self, shop: Vertical, connector: OrderConnector, *,
                 clock: Callable[[], datetime] = lambda: datetime.now().astimezone()) -> None:
        unknown = [name for name in shop.capabilities if name not in CAPABILITIES]
        if unknown:
            raise ValueError(f"{shop.id}: vertical.yaml names capabilities that do not exist: {', '.join(unknown)}")
        self.shop = shop
        self.menu = shop.catalogue
        self._clock = clock
        self.capabilities: list[Capability] = [CAPABILITIES[name](shop, connector) for name in shop.capabilities]
        catalog = next((c for c in self.capabilities if isinstance(c, CatalogCapability)), None)
        ordering = next((c for c in self.capabilities if isinstance(c, OrderingCapability)), None)
        if catalog is None or ordering is None:
            raise ValueError(f"{shop.id}: the talk_to_order job needs the catalog and ordering capabilities")
        self.catalog, self.ordering = catalog, ordering
        checked = JOB_ENFORCES.union(*(c.enforces for c in self.capabilities))
        unchecked = sorted(shop.policies.enforced_ids() - checked)
        if unchecked:
            raise ValueError(f"{shop.id}: enforced policies that no code checks: {', '.join(unchecked)}")
        self._tools: dict[str, Capability] = {spec.name: c for c in self.capabilities for spec in c.tool_specs()}
        self.guard = SpeechGuard(shop, self._order_amounts, lambda: self.ordering.state == "added")
        self.closing_line = CLOSING_LINE.format(name=self.menu.name)
        self._time_limit_line = TIME_LIMIT_LINE.format(minutes=f"{shop.policies.limits.max_call_minutes:g}")
        opened = self.menu.is_open(clock())
        greeting = (GREETING.format(name=self.menu.name) if opened
                    else CLOSED_GREETING.format(name=self.menu.name, opens=_hhmm(self.menu.opening_hours.opens)))
        self.opening: Opening | None = Opening(0.0, OPENING_TEXT.format(line=greeting), line=greeting)
        self._open_at_start = opened
        self.refused: list[RefusedCall] = []
        self._goodbye_heard = False
        self._turn_open = False  # the customer has spoken and the agent has not answered yet
        self._strip_next = False  # the "Okay." was said: the agent's own filler after it is not
        self._closing_said = False
        self._closing_asked = False
        self._ended = False
        self._end_after_line: Callable[[str, str], bool] | None = None

    def bind(self, end_after_line: Callable[[str, str], bool]) -> None:
        self._end_after_line = end_after_line

    @property
    def max_call_secs(self) -> float | None:
        return self.shop.policies.limits.max_call_minutes * 60

    @property
    def time_limit_line(self) -> str:
        return self._time_limit_line

    # --- words

    def instructions(self) -> str:
        menu = self.menu
        hours = menu.opening_hours
        if self._open_at_start:
            status = (f"The shop is open until {_hhmm(hours.closes)}. Delivery takes about {menu.delivery_minutes} "
                      f"minutes and costs {_number(menu.fees.delivery)} {menu.currency}. The minimum order is "
                      f"{_number(menu.minimum_order)} {menu.currency} of food.")
            if menu.delivery_areas:
                status += f" Delivery areas: {', '.join(menu.delivery_areas)}."
        else:
            status = (f"The shop is closed now. It opens at {_hhmm(hours.opens)}. Tell the customer, answer questions "
                      "about the menu, and take no order.")
        if menu.payment:
            status += f" Payment: {menu.payment}."
        guidance = "\n".join(f"- {policy.rule}" for policy in self.shop.policies.guidance)
        return PROMPT.format(name=menu.name, status=status, currency=menu.currency,
                             currency_words=CURRENCY_WORDS.get(menu.currency, menu.currency),
                             minutes=f"{self.shop.policies.limits.max_call_minutes:g}", guidance=guidance,
                             capabilities="\n\n".join(c.instructions() for c in self.capabilities),
                             closing=self.closing_line)

    def tool_specs(self) -> tuple[ToolSpec, ...]:
        return (*(spec for c in self.capabilities for spec in c.tool_specs()), END_CALL_SPEC)

    def nudge_text(self) -> str:
        return NUDGE_TEXT

    def stt_hint(self) -> str:
        names = list(dict.fromkeys(item.name for item in self.menu.items()))
        return f"{self.menu.name} order: {', '.join(names)}."

    def key_terms(self) -> tuple[str, ...]:
        words = [word for item in self.menu.items() for word in (item.name, *item.also)]
        words += [word for topping in self.menu.toppings for word in (topping.name, *topping.also)]
        return tuple(dict.fromkeys(words))

    def spoken_text(self, sentence: str) -> str:
        return self.guard(sentence)

    def once_lines(self) -> tuple[OnceLine, ...]:
        return (OnceLine(self.closing_line, self._closing_line_said), OnceLine(self._time_limit_line, self._time_up))

    def _order_amounts(self) -> set[Decimal]:
        amounts = {self.ordering.total(), self.ordering.total() + self.menu.fees.delivery}
        for line in self.ordering.lines():
            price = self.ordering.unit_price(line)
            if price is not None:
                amounts |= {price, price * line.quantity, Decimal(line.quantity)}
        return amounts

    # --- the end

    def _finished(self) -> bool:
        return self._goodbye_heard or self.ordering.state in ("added", "unknown")

    def _outcome(self) -> str:
        return {"added": ORDERED, "unknown": UNCONFIRMED}.get(self.ordering.state, NO_ORDER)

    def _closing_line_said(self) -> bool:
        if not self._finished() or self._ended or self._end_after_line is None:
            return False
        self._closing_said = True
        if not self._end_after_line(self._outcome(), "the closing line was said"):
            return False
        self._ended = True
        return True

    def _time_up(self) -> bool:
        """The time-limit line was said (the session asked for it): the call ends as time_limit, nothing more sent."""
        if self._ended or self._end_after_line is None:
            return False
        minutes = f"{self.shop.policies.limits.max_call_minutes:g}"
        if not self._end_after_line(TIME_LIMIT, f"the call reached its limit of {minutes} minutes"):
            return False
        self._ended = True
        return True

    # --- conversation events

    def heard(self, text: str) -> None:
        self._goodbye_heard = says_goodbye(text)
        self._turn_open, self._strip_next = True, False
        self._closing_said = self._closing_asked = False
        for capability in self.capabilities:
            capability.heard(text)

    def said(self, text: str, *, spoken: bool = True) -> None:
        self._turn_open = False
        for capability in self.capabilities:
            capability.said(text)
        if self._finished() and is_agents_goodbye(text):
            self._closing_said = True

    # --- a short "Okay." while the tools run (replies were mostly tool steps in silence, 2026-12-27)

    def acknowledgement(self, tools: list[str], call_over: bool) -> str | None:
        """ "Okay.", once a customer turn, when it starts by changing the order; not for a question or the goodbye."""
        if call_over or not self._turn_open or END_CALL in tools or not ACK_TOOLS & set(tools):
            return None
        self._turn_open, self._strip_next = False, True
        return ACK_WORD

    def after_acknowledgement(self, text: str) -> str:
        """The agent's next sentence: dropped if it is only a filler, else without a leading "Okay,"; until one is
        kept."""
        if not self._strip_next or not text.strip():
            return text
        if _FILLER_ONLY.fullmatch(text):
            return ""
        self._strip_next = False
        rest = _LEADING.sub("", text, count=1)
        return rest[:1].upper() + rest[1:] if rest != text else text

    # --- tools

    async def dispatch(self, tool: str, arguments: Mapping | None) -> ToolOutcome:
        outcome = await self._dispatch(tool, arguments)
        if not outcome.ok:
            self.refused.append(RefusedCall(tool=tool, arguments=dict(arguments or {}), message=outcome.message))
        return outcome

    async def _dispatch(self, tool: str, arguments: Mapping | None) -> ToolOutcome:
        if tool == END_CALL:
            return self._end_call(arguments)
        capability = self._tools.get(tool)
        if capability is None:
            return ToolOutcome(False, f"There is no tool called {tool}.")
        if tool in ORDER_TOOLS and not self.menu.is_open(self._clock()):
            opens = _hhmm(self.menu.next_opening(self._clock()).time())
            return ToolOutcome(False, f"The shop is closed now; it opens at {opens}. Tell the customer; no order can be "
                                      "taken until then.")
        return await capability.dispatch(tool, arguments)

    def _end_call(self, arguments: Mapping | None) -> ToolOutcome:
        if self._ended:
            return ToolOutcome(False, "Refused: the call has already ended.", run_llm=False)
        reason = (arguments or {}).get("reason")
        if not isinstance(reason, str) or not reason.strip():
            return ToolOutcome(False, "Refused: end_call needs a reason, in a few words.")
        if self.ordering.state == "sending":
            return ToolOutcome(False, "Refused: the order is being sent; wait for the website's answer.")
        if not self._finished():
            return ToolOutcome(False, "Refused: the customer has not finished. Keep helping them; only they end the "
                                      "call (or it ends once the order is sent and they need nothing else).")
        if not self._closing_said and not self._closing_asked:
            self._closing_asked = True
            return ToolOutcome(False, f'Refused: the customer has not heard a goodbye yet. Say exactly '
                                      f'"{self.closing_line}" now; the call then ends by itself.')
        self._ended = True
        return ToolOutcome(True, "Call ended.", run_llm=False, ended=True, end=(self._outcome(), reason.strip()))

    # --- report

    def build_report(self, outcome: str, reason: str, transcript: list[TranscriptLine], started_at: datetime,
                     ended_at: datetime) -> TalkToOrderReport:
        if outcome not in OUTCOMES:
            raise ValueError(f"not a talk-to-order outcome: {outcome!r}")
        lines = []
        for line in self.ordering.lines():
            item = self.menu.item(line.item_id)
            toppings = [t.name for t in (self.menu.topping(t) for t in line.toppings) if t is not None]
            lines.append(ReportLine(item_id=line.item_id, name=item.name if item else line.item_id, size=line.size,
                                    quantity=line.quantity, toppings=toppings,
                                    price=self.ordering.unit_price(line) or Decimal(0)))
        answer = self.ordering.answer
        if answer is None and self.ordering.state == "sending":  # the call ended before the website answered
            answer = SubmitResult.unknown("the call ended before the website answered")
        return TalkToOrderReport(
            outcome=outcome, reason=reason, shop_id=self.shop.id, currency=self.menu.currency, order=lines,
            total=self.ordering.total(), state=self.ordering.state, order_id=self.ordering.order_id,
            answer=None if answer is None else {"status": answer.status, "reason": answer.reason},
            refused=list(self.refused), lookups=list(self.catalog.lookups), blocked_sentences=list(self.guard.blocked),
            transcript=customer_transcript(transcript), started_at=started_at, ended_at=ended_at)

    def summary(self, report: TalkToOrderReport) -> str:
        return summarise(report, self.menu.name)

    def dropped_reason(self) -> str:
        count = len(self.ordering.lines())
        return f"the customer left before the end, with {count} item{'' if count == 1 else 's'} in the order"

    def result_message(self, report: TalkToOrderReport) -> dict:
        return result_message(report, self.job_id)


__all__ = ["CAPABILITIES", "DROPPED", "JOB_ENFORCES", "JOB_ID", "TalkToOrderJob"]
