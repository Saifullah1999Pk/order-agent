"""The help line's tools (spec 011 T078): ``lookup_menu`` and ``end_call``, their specs and their checks in code.

lookup_menu answers only from the restaurant file (model/menu_lookup.py) and records each lookup with its time.
end_call is the caller's: it is accepted only after the caller said goodbye (FR-004: the caller ends the call, the
agent says one closing line and calls end_call) and ends the call as "answered". If the closing line has not been said
since that goodbye, end_call is refused once, with the line to say (voice call 20261214-071228: Gemini called end_call
with no words and the call hung up in silence); a second end_call is accepted, so a stubborn LLM cannot loop. Dispatch
never raises; an unknown tool or bad arguments get a plain refusal.
"""

import re
from collections.abc import Callable, Mapping
from datetime import datetime

from loguru import logger

from order_agent.controller.job import HandOver, ReachPerson
from order_agent.controller.tools import HAND_OVER, ToolOutcome
from order_agent.controller.toolspecs import ToolSpec
from order_agent.jobs.help_line.report import ANSWERED, HANDED_OVER, WHOLE_MENU, Lookup
from order_agent.model.menu_lookup import MenuLookup, lookup
from order_agent.model.restaurant import Restaurant

MAX_QUERY = 200
CLOSING_LINE = "Thank you for calling {name}. Goodbye."

LOOKUP_MENU_SPEC = ToolSpec(
    name="lookup_menu",
    description=(
        "Look something up in the restaurant's menu file: a dish (gives its price), a menu section (lists its dishes "
        "and prices), the whole menu ('menu': the sections and their dish names), or the delivery fee, "
        "tax or minimum order. Call it for every dish or price question before you answer; the result is the only source of prices."
    ),
    properties={"query": {"type": "string",
                          "description": "The dish, section or fee the caller asked about, e.g. 'malai boti', 'BBQ', "
                                         "'menu', 'delivery fee'."}},
    required=["query"],
)
END_CALL_SPEC = ToolSpec(
    name="end_call",
    description=(
        "End the call. Only after the caller has said goodbye: say the closing line out loud first, then call "
        "this. "
        "Never end the call while the caller may still have a question."
    ),
    properties={"reason": {"type": "string", "description": "Why the call ends, in a few words."}},
    required=["reason"],
)
HAND_OVER_SPEC = ToolSpec(
    name=HAND_OVER,
    description=(
        "Connect the caller with a person. Only when they ask for one, or when you could not help them twice in a row. Say "
        "nothing before it: the caller is told that they are being connected. The result says if nobody was free."
    ),
    properties={},
    required=[],
)
TOOL_SPECS = (LOOKUP_MENU_SPEC, END_CALL_SPEC)
MAX_HAND_OVERS = 2  # tries per call
WAIT_LINE = "One moment please, I'll connect you to a person."
INTRODUCTION = "Hello, I have a customer on the line who {wish}, so I'll leave the two of you to talk."
ASKS_FOR_A_PERSON = "would like to speak to a person"
MAX_QUOTE = 120  # characters of the caller's question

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


_OWN_GOODBYE = re.compile(r"\b(?:good\s*-?\s*bye|bye|(?:allah|khuda)\s+hafiz)\b", re.I)


def is_agents_goodbye(text: str) -> bool:
    """Whether the agent's words say goodbye; not a question about one ("before we say goodbye?")."""
    return bool(_OWN_GOODBYE.search(text)) and "?" not in text


_PERSON = re.compile(r"\b(?:person|human|someone|somebody|manager|staff|agent|operator|representative|real\s+people)\b", re.I)


def introduction(lines: list[str]) -> str:
    """What the person is told, from what the caller said: the last question that was not about getting a person."""
    asked = next((line.strip() for line in reversed(lines)
                  if _QUESTION.search(line) and not _PERSON.search(line) and len(line) <= MAX_QUOTE), None)
    return INTRODUCTION.format(wish=f'asked: "{asked}"' if asked else ASKS_FOR_A_PERSON)


def _rs(amount) -> str:
    return f"Rs {amount:f}"


def _say_sizes(names: list[str]) -> str:
    """The instruction to say a bracketed size, as a person would: "chicken karahi (half)" -> "half chicken karahi"."""
    sized = [m for m in (re.fullmatch(r"\s*(.+?)\s*\(([^)]+)\)\s*", name) for name in names) if m]
    return f" Say the size: {', '.join(f'"{m[2]} {m[1]}"' for m in sized)}." if sized else ""


def _message(found: MenuLookup) -> str:
    if found.menu:
        sections = "; ".join(f"{name}: {', '.join(dishes)}" for name, dishes in found.menu)
        return (f"The menu's sections and their dishes: {sections}. Tell the caller the sections and offer to say more "
                "about one. Look a section or dish up before giving a price.")
    if found.section is not None:
        dishes = "; ".join(f"{name}, {_rs(price)}" for name, price in found.items)
        count = len(found.items)
        all_of_them = f" Name all {count} dishes to the caller, not only some." if count > 1 else ""
        return (f"On the menu, {found.section} has {count} dish{'es' if count != 1 else ''}: {dishes}.{all_of_them}"
                f"{_say_sizes([name for name, _ in found.items])}")
    if found.found:
        return f"On the menu: {found.item}, {_rs(found.price_pkr)}.{_say_sizes([found.item])}"
    if found.unknown:
        dishes = f" The menu has: {', '.join(found.similar)}." if found.similar else ""
        return (f"The menu file does not say what is {found.unknown}.{dishes} Tell the caller you do not have that "
                "information; do not guess, and do not say it is missing from the menu.")
    if found.similar:  # maybe a spelling variant ("seekh kebab"): the agent decides, with the menu's names
        return (f"No exact match for {found.query}. The menu has: {', '.join(found.similar)}. If the caller meant one "
                f"of these, look it up and give its price; otherwise say {found.query} is not on the menu, with no "
                "price.")
    return f"Not on the menu: {found.query}. Say plainly that it is not on the menu and give it no price."


class HelpLineTools:
    def __init__(self, restaurant: Restaurant, *, clock: Callable[[], datetime] = datetime.now,
                 reach_person: ReachPerson | None = None) -> None:
        self.restaurant = restaurant
        self.lookups: list[Lookup] = []
        self.closing_line = CLOSING_LINE.format(name=restaurant.name)
        self.goodbye_heard = False
        self.closing_said = False  # since the caller's latest line; set by the job when the line has been spoken
        self.ended = False
        self._closing_asked = False  # end_call was refused once for this goodbye
        self._clock = clock
        self._reach_person = reach_person
        self._hand_overs = 0
        self._handing_over = False
        self._lines: list[str] = []  # the caller's

    def heard(self, text: str) -> None:
        """Decided from the caller's latest line only: a question after a goodbye takes it back."""
        self.goodbye_heard = says_goodbye(text)
        self.closing_said = self._closing_asked = False
        self._lines.append(text)

    @property
    def can_hand_over(self) -> bool:
        return self._reach_person is not None and self._hand_overs < MAX_HAND_OVERS

    async def dispatch(self, tool: str, arguments: Mapping | None) -> ToolOutcome:
        try:
            if tool == "lookup_menu":
                return self._lookup(arguments)
            if tool == "end_call":
                return self._end_call(arguments)
            if tool == HAND_OVER and self._reach_person is not None:
                return await self._hand_over()
        except Exception as exc:  # noqa: BLE001 - never raise into the head
            return ToolOutcome(ok=False, message=f"Refused: {tool} could not be run ({type(exc).__name__}).")
        return ToolOutcome(ok=False, message=f"Refused: there is no tool called {tool!r}. Use lookup_menu or end_call.")

    async def _hand_over(self) -> ToolOutcome:
        if self.ended:
            return ToolOutcome(ok=False, message="Refused: the call has already ended.", run_llm=False)
        nobody = ("Nobody is free to talk right now. Tell the caller so, and that they can call again later; then offer to go "
                  "on helping with the menu.")
        if self._handing_over:
            return ToolOutcome(ok=False, message="Refused: the caller is being connected already.", run_llm=False)
        if not self.can_hand_over:
            return ToolOutcome(ok=False, message=f"Refused: you have tried that {MAX_HAND_OVERS} times. {nobody}")
        self._hand_overs += 1
        self._handing_over = True
        try:
            connected = await self._reach_person(HandOver(WAIT_LINE, introduction(self._lines)))
        except Exception as exc:  # noqa: BLE001 - to the caller it is the same
            logger.error(f"Nobody could be reached ({type(exc).__name__})")
            connected = False
        finally:
            self._handing_over = False
        if not connected:
            return ToolOutcome(ok=False, message=nobody)
        self.ended = True
        return ToolOutcome(ok=True, message="The caller is talking to a person now. Say nothing more.", run_llm=False,
                           ended=True, end=(HANDED_OVER, "the caller was connected with a person"))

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
        item = WHOLE_MENU if found.menu else found.section if found.section is not None else found.item
        self.lookups.append(Lookup(query=query, found=found.found, item=item, price_pkr=found.price_pkr,
                                   at=self._clock(), unknown=found.unknown))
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
        if not self.closing_said and not self._closing_asked:
            self._closing_asked = True
            return ToolOutcome(ok=False, message=f'Refused: the caller has not heard a goodbye yet. Say exactly '
                                                 f'"{self.closing_line}" now; the call then ends by itself.')
        self.ended = True
        return ToolOutcome(ok=True, message="Call ended.", run_llm=False, ended=True, end=(ANSWERED, reason))
