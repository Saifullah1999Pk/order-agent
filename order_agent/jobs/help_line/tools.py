"""The help line's tools (spec 011 T078): ``lookup_menu`` and ``end_call``, their specs and their checks in code.

lookup_menu answers only from the restaurant file (model/menu_lookup.py) and records each lookup with its time.
end_call is the caller's: it is accepted only after the caller said goodbye (FR-004: the caller ends the call, the
agent says one closing line and calls end_call) and ends the call as "answered". Dispatch never raises; an unknown
tool or bad arguments get a plain refusal.
"""

import re
from collections.abc import Callable, Mapping
from datetime import datetime

from order_agent.controller.tools import ToolOutcome
from order_agent.controller.toolspecs import ToolSpec
from order_agent.jobs.help_line.report import ANSWERED, Lookup
from order_agent.model.menu_lookup import MenuLookup, lookup
from order_agent.model.restaurant import Restaurant

MAX_QUERY = 200

LOOKUP_MENU_SPEC = ToolSpec(
    name="lookup_menu",
    description=(
        "Look something up in the restaurant's menu file: a dish (gives its price), a menu section (lists its dishes "
        "and prices), or the delivery fee, tax or minimum order. Call it for every dish or price question before you "
        "answer; the result is the only source of prices."
    ),
    properties={"query": {"type": "string",
                          "description": "The dish, section or fee the caller asked about, e.g. 'malai boti', 'BBQ', "
                                         "'delivery fee'."}},
    required=["query"],
)
END_CALL_SPEC = ToolSpec(
    name="end_call",
    description=(
        "End the call. Only after the caller has said goodbye: say one short closing line, then call this. "
        "Never end the call while the caller may still have a question."
    ),
    properties={"reason": {"type": "string", "description": "Why the call ends, in a few words."}},
    required=["reason"],
)
TOOL_SPECS = (LOOKUP_MENU_SPEC, END_CALL_SPEC)

_GOODBYE = re.compile(
    r"\b(?:good\s*-?\s*bye|bye(?:\s*-?\s*bye)?|(?:allah|khuda)\s+hafiz|that'?s\s+all|that\s+is\s+all|that'?s\s+it|"
    r"nothing\s+else)\b",
    re.I,
)


_QUESTION = re.compile(r"\?|\b(?:what|which|how|where|when|why|who|is\s+there|are\s+there|do\s+you|does|"
                       r"can\s+you|could\s+you)\b", re.I)


def says_goodbye(text: str) -> bool:
    """Whether the caller's line ends the conversation ("bye", "Allah Hafiz", "that's all"); a line with a question in
    it ("That's it for BBQ? What about drinks?") does not."""
    return bool(_GOODBYE.search(text)) and not _QUESTION.search(text)


def _rs(amount) -> str:
    return f"Rs {amount:f}"


def _message(found: MenuLookup) -> str:
    if found.section is not None:
        dishes = "; ".join(f"{name}, {_rs(price)}" for name, price in found.items)
        return f"On the menu, {found.section}: {dishes}."
    if found.found:
        return f"On the menu: {found.item}, {_rs(found.price_pkr)}."
    if found.similar:  # maybe a spelling variant ("seekh kebab"): the agent decides, with the menu's names
        return (f"No exact match for {found.query}. The menu has: {', '.join(found.similar)}. If the caller meant one "
                f"of these, look it up and give its price; otherwise say {found.query} is not on the menu, with no "
                "price.")
    return f"Not on the menu: {found.query}. Say plainly that it is not on the menu and give it no price."


class HelpLineTools:
    def __init__(self, restaurant: Restaurant, *, clock: Callable[[], datetime] = datetime.now) -> None:
        self.restaurant = restaurant
        self.lookups: list[Lookup] = []
        self.goodbye_heard = False
        self.ended = False
        self._clock = clock

    def heard(self, text: str) -> None:
        """Decided from the caller's latest line only: a question after a goodbye takes it back."""
        self.goodbye_heard = says_goodbye(text)

    async def dispatch(self, tool: str, arguments: Mapping | None) -> ToolOutcome:
        try:
            if tool == "lookup_menu":
                return self._lookup(arguments)
            if tool == "end_call":
                return self._end_call(arguments)
        except Exception as exc:  # noqa: BLE001 - never raise into the head
            return ToolOutcome(ok=False, message=f"Refused: {tool} could not be run ({type(exc).__name__}).")
        return ToolOutcome(ok=False, message=f"Refused: there is no tool called {tool!r}. Use lookup_menu or end_call.")

    @staticmethod
    def _text(arguments: Mapping | None, name: str) -> str | None:
        if not isinstance(arguments, Mapping):
            return None
        value = arguments.get(name)
        if not isinstance(value, str) or not value.strip() or len(value) > MAX_QUERY:
            return None
        return value.strip()

    def _lookup(self, arguments: Mapping | None) -> ToolOutcome:
        query = self._text(arguments, "query")
        if query is None:
            return ToolOutcome(ok=False, message=f"Refused: lookup_menu needs a query, the dish, section or fee asked "
                                                 f"about (1 to {MAX_QUERY} characters).")
        found = lookup(self.restaurant, query)
        item = found.section if found.section is not None else found.item
        self.lookups.append(Lookup(query=query, found=found.found, item=item, price_pkr=found.price_pkr,
                                   at=self._clock()))
        return ToolOutcome(ok=True, message=_message(found))

    def _end_call(self, arguments: Mapping | None) -> ToolOutcome:
        if self.ended:
            return ToolOutcome(ok=False, message="Refused: the call has already ended.", run_llm=False)
        reason = self._text(arguments, "reason")
        if reason is None:
            return ToolOutcome(ok=False, message="Refused: end_call needs a reason, in a few words.")
        if not self.goodbye_heard:
            return ToolOutcome(ok=False, message="Refused: the caller has not said goodbye. Only the caller ends this "
                                                 "call; keep answering their questions.")
        self.ended = True
        return ToolOutcome(ok=True, message="Call ended.", run_llm=False, ended=True, end=(ANSWERED, reason))
