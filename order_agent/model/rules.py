"""Deterministic rules engine. Every LLM tool call goes through OrderSession.

No Pipecat imports here: this must stay pure Python so it can be tested alone.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil
from decimal import Decimal
from typing import Literal

from order_agent.model.brief import OrderBrief, WantedLine
from order_agent.model.matching import clauses, match_line, mentions_unavailable, normalise  # mentions_unavailable: re-exported
from order_agent.model.planning import HeardMenu, PlanLine, is_hold, plan_refusal
from order_agent.model.spoken_numbers import amounts_in


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    message: str


@dataclass
class ToolEvent:
    tool: str
    args: dict
    ok: bool
    message: str
    at: datetime


@dataclass
class CartItem:
    name: str  # as the restaurant said it
    line_item: str  # the brief line it fills
    quantity: int
    unit_price_pkr: Decimal | None  # None: the restaurant has not given this item's price


def _fmt(amount: Decimal) -> str:
    return f"{amount:f}"


def _say(amount: Decimal) -> str:
    """An amount as the bot says it: a whole number without ".0" (Gemini sends 300.0; review 2026-12-06)."""
    return f"{amount.to_integral_value():f}" if amount == amount.to_integral_value() else _fmt(amount)


# Spec 003 FR-004: the exact words to end an over-budget call. Instructions alone did not stop the LLM
# asking for fewer than its brief; an exact line to repeat is easier for a small model to follow.
OVER_BUDGET_GOODBYE = "I'm sorry, that is over my budget, so I won't order today. Thank you, goodbye."
END_OVER_BUDGET = f'say exactly "{OVER_BUDGET_GOODBYE}" and call end_call with outcome not_ordered'
# Menu mode (review fix 2026-12-10): a price the restaurant cannot make clear (a total only, "two for 1700", speech to
# text "8 50") would stall the plan forever. The exact line lets code end the call, like the over-budget goodbye.
NO_PRICES_GOODBYE = "I'm sorry, I can't get clear prices, so I won't order today. Thank you, goodbye."
# An agent line asking a price ("How much is one mutton seekh kabab?"), for counting how often an item's price was asked.
_PRICE_QUESTION = re.compile(r"\b(?:how\s+much|prices?|costs?|rates?|kitne|kitna|kitni)\b", re.I)
# A total that still does not match after the restaurant was asked to itemise (audio run 20261130-140214: the bot
# asked again and again until max duration). The exact line lets code end the call, like the over-budget goodbye.
MISMATCH_GOODBYE = "I'm sorry, the total does not match the prices you gave, so I won't order today. Thank you, goodbye."
# Spec 009: 69 of 80 ordered calls ended without the bot saying anything after confirming (31 right after "Would you
# like to place the order?"). The exact line lets code end the call as ordered once it has been said.
ORDER_GOODBYE = "Yes, please go ahead with the order. Thank you, goodbye."
END_MISMATCH = f'say exactly "{MISMATCH_GOODBYE}" and call end_call with outcome not_ordered'

# Spec 005 follow-up: a fee, tax or minimum of 0 must be one the restaurant said is none (run 20261130-121742,
# where the bot recorded "no minimum" after the restaurant ignored the question). "Including delivery" is not
# "no delivery fee". "No problem, ..." is not a "no".
_NO = r"\bno\b(?!\s+problem)[^.?!\d]{0,30}"
_AFTER = r"(?![^.?!,;]{0,14}\d)"  # "No, the delivery fee is Rs 150" is not "no delivery fee" (an amount follows)
_IS_ZERO = r"\s+(?:is|of)\s+(?:rs\.?\s*)?(?:zero|0|nil|nothing)\b"  # "the minimum order is zero" (replay 20261130-122949)
# Roman Urdu, as staff in Pakistan often say it (2026-12-04): "tax nahi hai", "koi minimum order nahi hai".
_NAHI = r"\s+(?:bhi\s+)?(?:nahi|nahin|nai)\b"
_TAX = r"(?:tax(?:es)?|gst)"  # GST: Pakistan's sales tax
_NONE_SAID = {
    "delivery fee": re.compile(_NO + r"\b(?:delivery\s+)?(?:fees?|charges?)\b" + r"|\bfree\s+delivery\b|\bdelivery\s+is\s+free\b"
                               r"|\b(?:delivery\s+)?(?:fee|charge)" + _IS_ZERO +
                               r"|\bdon[’']?t\s+charge\s+(?:for\s+)?delivery\b|\bwithout\s+(?:a\s+|any\s+)?delivery\s+(?:fee|charge)\b"
                               r"|\b(?:delivery\s+)?(?:fees?|charges?)" + _NAHI, re.I),
    "tax": re.compile(_NO + r"\b" + _TAX + r"\b" + r"|\b" + _TAX + _IS_ZERO + r"|\bdon[’']?t\s+charge\s+(?:any\s+)?" + _TAX + r"\b|\b" + _TAX + r"[- ]free\b"
                      r"|\bwithout\s+" + _TAX + r"\b|\b" + _TAX + _NAHI, re.I),
    "minimum order": re.compile(_NO + r"\bmin(?:imum)?\b(?!\s*(?:utes?|s)\b)" + r"|\bminimum(?:\s+order)?" + _IS_ZERO + r"|\bdon[’']?t\s+have\s+(?:a|any)\s+minimum\b|\bwithout\s+(?:a|any)\s+minimum\b"
                                r"|\bminimum(?:\s+order)?" + _NAHI, re.I),
}

# What an agent line asks about, so a bare "no" in the restaurant's reply can answer it (terse_staff 20261130-153555).
_ASKS = {
    "delivery fee": re.compile(r"\bdelivery\s+(?:fees?|charges?)\b|\bfees?\b", re.I),
    "tax": re.compile(r"\b" + _TAX + r"\b", re.I),
    "minimum order": re.compile(r"\bminimum\b", re.I),
}
# Review fix 2026-12-01: only a question about whether something exists. "Does that total include the delivery
# fee?" or "The fee is 150, right?" answered "no" does not mean there is no fee.
_EXISTS = re.compile(r"\b(?:is\s+there|are\s+there|any|do\s+you\s+(?:charge|have)|there\s+is|there's|whether|if\s+there)\b", re.I)
# "No sir.", "Ji nahi." (2026-12-04): a polite word or the Urdu "nahi" does not change a bare no.
_BARE_NO = re.compile(r"\s*(?:(?:ji|jee)\b[\s,]*)?(?:no|nope|none|nah|nahi|nahin)\b[\s.!,]*(?:(?:sir|madam|ma[’']?am|ji|jee|bhai)\b[\s.!,]*)?"
                      r"(?:there\s+is\s*n[o']t(?:\s+any)?|none|thanks?|thank\s+you)?[\s.!]*", re.I)


# Spec 008 FR-003: whether a line makes an amount the price of one item ("each", "per", "one ...") or is about a
# total ("your order ... will be Rs 1300", run 20261201-154107). A terse "1950." is neither (20261201-161714).
_PER_ONE = re.compile(r"(?<![a-z])(?:each|per|apiece|a\s+piece)\b", re.I)  # also Whisper's "RS900EACH"
_NUMBER_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten"}
_ONE = re.compile(r"\bone\b", re.I)  # "one chicken biryani is 900"; not in "two biryani and one raita, total 1950"
_TOTAL_TALK = re.compile(r"\b(?:total\w*|subtotal|order|comes?\s+to|altogether|all\s+together|in\s+all|both|everything|bill)\b", re.I)


# What follows a "no ..." match decides whether it stands (noise replay of 395 saved calls, 2026-12-01: Whisper may
# drop punctuation, so "fee 150 no tax no minimum 45 minutes" must still be no tax and no minimum).
# "and" starts a new part (Saif's browser call 2026-12-06: "There is no tax and the raita can come for 50 rupees").
# Not "and it's 1000" / "and that is 150": the pronoun links the amount back (review 2026-12-06).
_NONE_CUT = re.compile(r"[.?!,;]|\b(?:no|not|and(?!\s+(?:it|that|this)(?:['’]s|\s+is|\s+will\s+be|['’]ll\s+be)\b)|tax(?:es)?|minimum|min|delivery|fees?|charges?|total|minutes?|mins?|hours?|hrs?)\b", re.I)
# With punctuation lost, Whisper still capitalises a new sentence ("... no minimum order The chicken biryani is
# Rs 900"); "Rs", "RS" and "PKR" are not sentence starts. Case-sensitive on purpose.
_NEW_SENTENCE = re.compile(r"(?<=\s)(?!(?:Rs|RS|PKR)\b)[A-Z][a-z]+\b")
# Delivery times the restaurant can say in hours (pre-mortem 2026-12-01).
_HOUR_PHRASES = (
    (re.compile(r"\bhalf\s+an?\s+hour\b", re.I), Decimal(30)),
    (re.compile(r"\b(?:an?|one)\s+hour\s+and\s+a\s+half\b|\b(?:one|1)\s+and\s+a\s+half\s+hours?\b|\b1\.5\s*hours?\b", re.I), Decimal(90)),
    (re.compile(r"\b(?:an?|one|1)\s+hour\b", re.I), Decimal(60)),
)
_HOURS = re.compile(
    r"\b(\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+(and\s+a\s+half\s+)?hours?\b", re.I
)
_HOUR_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
_CLOCK = re.compile(
    r"\b(?:by|at|around|before|until)\s+(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
    r"(?:[:.](\d\d))?\s*(a\.?m\.?|p\.?m\.?|o'?clock)?",
    re.I,
)
_NONE_TIME = re.compile(r"(?:minutes?|mins?|hours?|hrs?)", re.I)
_NONE_LEAD = re.compile(r"^\s*(?:order|amount|charges?|fees?)\b", re.I)  # "no minimum order ...", "no delivery charges ..."
_NONE_LINK = re.compile(r"^\s*(?:is|was|of|are|=|:|will\s+be|would\s+be|comes?\s+to|costs?)\b|^\s*[=:]", re.I)
_NONE_CANCEL = re.compile(r"\b(?:included|including|extra|plus|applies|apply|charged|added|but|percent)\b|%", re.I)
_NUMBER_TAIL = re.compile(
    r"(?:[\s,-]*(?:rs\.?|\d[\d,]*(?:\.\d+)?|zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen"
    r"|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
    r"|hundred|thousand|and|about|around))+\s*$",
    re.I,
)


def _none_stands(said: str, rest: str) -> bool:
    """Whether a "no fee/tax/minimum" match stands, given its own words and the text after it.

    It does not stand if the fee is said to be included, extra or added ("No tax, delivery fee included"), or if an
    amount that belongs to it follows ("No, the delivery fee is one hundred and fifty rupees"). An amount after the
    next keyword or "no" belongs to that ("no tax no minimum"), and one right before "minutes" is a time."""
    if _NONE_CANCEL.search(said):
        return False
    rest = _NONE_LEAD.sub("", rest)
    cut = _NONE_CUT.search(rest)
    sentence = _NEW_SENTENCE.search(rest)
    if sentence and (cut is None or sentence.start() < cut.start()):
        rest = rest[: sentence.start()]
        cut = _NONE_CUT.search(rest)
    head = rest[: cut.start()] if cut else rest
    head = " ".join(head.split()[:8])  # an amount that belongs to it comes right after ("is one hundred and fifty rupees")
    if cut and (_NONE_TIME.fullmatch(cut.group(0)) or (cut.group(0).isalpha() and cut.group(0).lower() not in ("no", "not", "and")
                                                       and not _NONE_LINK.search(head))):
        # "no minimum 150 fee" / "no minimum 45 minutes": the number belongs to the next keyword or is a time
        # ("the delivery fee is 150 total 2250" keeps it: "is" links it back)
        head = _NUMBER_TAIL.sub("", head)
    if _NONE_CANCEL.search(head):
        return False
    return not {a for a in amounts_in(head) if a >= 10}  # zero and quantity-sized numbers ("two biryani") do not cancel it


def none_said_in(text: str) -> set[str]:
    """Which of "delivery fee", "tax", "minimum order" this line says is none (without the bare-"no" context)."""
    out = set()
    for what, pattern in _NONE_SAID.items():
        if any(_none_stands(m.group(0), text[m.end():]) for m in pattern.finditer(text)):
            out.add(what)
    return out


_FILLERS = re.compile(r"^\s*(?:(?:um+|uh+|er+|ah+|hmm+|well|so)\b[\s,.!]*)+", re.I)  # "Um, no." (noise replay)


# "no. 45 minutes.": a delivery time after the "no" does not change what it answers (scored run 8 terse_staff)
_TIME_TAIL = re.compile(r"[\s.,!]+(?:about\s+)?\d+(?:\s*(?:-|to)\s*\d+)?\s*(?:minutes?|mins?)[\s.!]*$", re.I)


def _bare_no(text: str) -> bool:
    text = _TIME_TAIL.sub("", _FILLERS.sub("", text))
    return bool(_BARE_NO.fullmatch(text)) and not re.search(r"\d", text)


_OVER_BUDGET = re.compile(r"over (?:the|your) budget", re.I)

# The restaurant agreeing with the bot's total line (review 2026-12-06); "ji", "haan", "theek" as staff in Pakistan say it.
_AGREED = re.compile(r"\b(?:yes|yeah|yep|yup|right|correct|sure|okay|ok|sorry|my mistake|true|ji|jee|haan|han|theek)\b", re.I)


# Only in reports written before 2026-12-06 (the eval suite still reads them); a wrong total now gets _total_line.
TOTAL_MISMATCH = (
    "Refused: the restaurant's total does not match the prices and fees you recorded. "
    "Do not tell the restaurant a total of your own. Ask them to itemise the total: each item with its price, then the delivery fee and tax. "
    "Do not edit the cart or the fees to make the totals match. Only if they clearly state a changed price or fee, correct it "
    "(add_item with price_corrected=true, or set_fees with corrected=true); if they cannot explain it, end the call as not_ordered."
)


def _closed(state: str, what: str) -> ToolResult:
    return ToolResult(False, f"Refused: the order is already {state}; {what} can no longer change.")


# Menu mode (a goal instead of a fixed list): the cart tools wait for an accepted plan_order.
PLAN_FIRST = "Refused: Make a plan first: ask what they have, then call plan_order."
FIXED_ORDER = "Refused: Your order is already fixed by your brief."
SAME_PLAN_REFUSAL = ("You got this same refusal before. Ask the restaurant to confirm the exact dish name, then plan with the "
                     "name they say.")
MENU_OVER_BUDGET = "Refused: That is over your budget"  # how a menu-mode over-budget refusal starts (_replan_text)
# Live call 20261210-121424: a corrected price over budget said to re-plan, and the agent gave up instead.
REPLAN_BEFORE_GIVING_UP = ("Refused: call plan_order again with cheaper items the restaurant offered before giving up; "
                           "if nothing fits, end the call.")

# Live call 20261214-073952: the avoid list was chicken, only chicken dishes had been offered, and the agent said the
# over-budget goodbye without asking for anything else. What the refusals that point at giving up have in common:
_LAST_RESORT = "only if nothing they offered"
# A question about other or cheaper food ("What else do you have?", "any other spicy dishes?"), not "Anything else you
# need from me?" or "any other charges?".
_OPTIONS_QUESTION = re.compile(
    r"\b(?:cheaper|less\s+expensive|(?:anything|something|what)\s+else|anything|something"
    r"|other\s+(?:\w+\s+){0,2}(?:options?|dish(?:es)?|items?|things?|food))\b", re.I)
_NOT_ABOUT_FOOD = re.compile(
    r"\b(?:need|want|know|help|tell|add|say|ask|from\s+(?:me|us)|charges?|fees?|tax(?:es)?|minimum)\b", re.I)
# An answer still to come: "One moment.", "Let me check.", "Hmm.", "Okay."
_FILLER_ANSWER = re.compile(r"\W*(?:(?:um+|uh+|hmm+|okay|ok|sure|yes|yeah|alright|well|so|sir|please|hello|ji|acha)\b\W*)*", re.I)
MAX_FILLER_ANSWERS = 2
_GOODBYE_FIRST, _GOODBYE_LAST = OVER_BUDGET_GOODBYE.replace("today. ", "today.|").split("|")
MAX_OPTIONS_HOLDS = 2  # how often the goodbye, or end_call, is held back for the question: never a loop


def _asks_for_options(text: str) -> bool:
    """Whether one of the questions in the agent's words asks for other or cheaper food."""
    return any(_OPTIONS_QUESTION.search(q) and not _NOT_ABOUT_FOOD.search(q) for q in re.findall(r"[^.?!]+\?", text))


def _no_answer_yet(text: str) -> bool:
    return is_hold(text) or bool(_FILLER_ANSWER.fullmatch(text))


def _same_words(a: str, b: str) -> bool:
    return " ".join(a.lower().split()) == " ".join(b.lower().split())


class OrderSession:
    def __init__(self, brief: OrderBrief, now: datetime, listen: bool = False, clock: Callable[[], datetime] | None = None):
        self.brief = brief
        # When each tool event happened, for the report; the rules themselves use `now` (the call's start).
        self._clock = clock or (lambda: self.now)
        # Spec 004: with listening on, a recorded price, non-zero fee or tax, or total must be one the
        # restaurant said (the controller turns it on and feeds hear()). Off for a bare session.
        self._listen = listen
        self._heard: set[Decimal] = set()
        self._said_none: set[str] = set()  # "delivery fee" / "tax" / "minimum order" the restaurant said is none
        self._asked: frozenset[str] = frozenset()  # what the agent's latest question asked about (for a bare "no")
        self._restaurant_lines = 0  # how many restaurant lines have been heard (for the mismatch goodbye)
        self._mismatch_at: int | None = None  # restaurant lines heard at the first "itemise" refusal
        self._lines: list[str] = []  # what the restaurant said, line by line (spec 008 FR-003)
        self._unit_asked: dict[tuple[frozenset[str], Decimal], int] = {}  # (item, price) -> restaurant lines when asked
        self._give_up_refused = False  # spec 008 FR-002: the complete-order refusal is given once
        self._agent_lines: list[str] = []  # what the agent said (spec 008 FR-005)
        self._order_asked: dict[frozenset[str], int] = {}  # item -> restaurant lines when told to say the order
        self._spoke_after_confirm = False  # spec 009: the agent said something after the order was confirmed
        self._asks: dict[str, int] = {}  # how many restaurant turns the agent asked about each of fee / tax / minimum
        self._asked_at: dict[str, int] = {}  # restaurant lines heard at the last counted ask (one per restaurant turn)
        self._silent_end_refused = False  # spec 009 FR-003: refused once, never twice
        self._floor_asked_at: int | None = None  # restaurant lines when asked to reconcile a price with its total (run 6)
        self._quote_conflict_noted = False  # an over-budget price next to a total within budget: asked once (2026-12-04)
        self._menu = HeardMenu()  # menu mode: the dishes the restaurant offered or affirmed (fed by hear / agent_said)
        self._planned = False  # menu mode: plan_order has been accepted, so brief.wanted is the plan
        self._last_plan_refusal: str | None = None  # menu mode: the previous plan_order's refusal, for the loop guard
        self._replan_refused = False  # menu mode: ending over budget without a re-plan was refused (once per call)
        self._options_asked_at: int | None = None  # menu mode: restaurant lines when the agent asked for other options
        self._options_sent_at: int | None = None  # the same, when its goodbye was last replaced by that question
        self._filler_answers = 0  # "one moment" after that question: at most MAX_FILLER_ANSWERS
        self._goodbyes_replaced = self._ends_held = 0  # at most MAX_OPTIONS_HOLDS each
        self._goodbye_held = False  # the rest of a replaced goodbye is still to come
        self._price_asks: list[tuple[int, frozenset[str]]] = []  # menu mode: (restaurant lines heard, words) per price question
        self._price_unclear: dict[frozenset[str], set[int]] = {}  # menu mode: item -> restaurant replies its price was unclear in
        self.now = now
        self.items: list[CartItem] = []
        self.delivery_fee_pkr: Decimal = Decimal(0)
        self.tax_pkr: Decimal = Decimal(0)
        self.minimum_order_pkr: Decimal | None = None
        self._fees_set = False
        self._fee_known = False  # set_fees may record the fee and the tax separately (FR-014)
        self._tax_known = False
        self._minimum_known = False  # spec 005: set_minimum_order (0 = none) has been recorded
        self._address_given = False  # spec 006: the agent has said its delivery address
        self._callback_given = False  # spec 006: the agent has said its callback number
        # What the restaurant first said, kept for the whole call (even after remove_item).
        self._price_lock: dict[frozenset[str], tuple[str, Decimal]] = {}
        self.state: Literal["open", "confirmed", "ended"] = "open"
        self.events: list[ToolEvent] = []
        self.delivery_eta: datetime | None = None
        self.quoted_total_pkr: Decimal | None = None
        # True when the order was confirmed against the restaurant's total alone (prices or fees unknown).
        self.confirmed_at_total_only = False

    # -- helpers -----------------------------------------------------------

    def _record(self, tool: str, args: dict, result: ToolResult) -> ToolResult:
        self.events.append(ToolEvent(tool, args, result.ok, result.message, self._clock()))
        return result

    def record_refusal(self, tool: str, args: dict, message: str) -> ToolResult:
        """Record a refusal made outside the rules engine (the Controller's same-turn guard), like any other event."""
        return self._record(tool, args, ToolResult(False, message))

    @property
    def listening(self) -> bool:
        return self._listen

    @property
    def planned(self) -> bool:
        """Menu mode: whether plan_order has been accepted (then brief.wanted is the plan)."""
        return self._planned

    def _plan_first(self) -> ToolResult | None:
        """Menu mode: the refusal for a cart tool used before a plan was accepted."""
        return ToolResult(False, PLAN_FIRST) if self.brief.menu_mode and not self._planned else None

    def agent_said(self, text: str) -> None:
        """Note whether a line the agent said gives its delivery address or callback number (spec 006)."""
        if self.brief.menu_mode:
            self._menu.agent_said(text)
            if "?" in text and _PRICE_QUESTION.search(text):
                self._price_asks.append((self._restaurant_lines, normalise(text)))
            if "?" in text and self._options_asked_at is None and (
                    self.options_question in text or (self._plan_trouble() and _asks_for_options(text))):
                self._options_asked_at = self._restaurant_lines
        self._agent_lines.append(text)
        if self.state == "confirmed" and text.strip():
            self._spoke_after_confirm = True  # spec 009
        callback = re.sub(r"\D", "", self.brief.callback_number)
        if callback and callback in re.sub(r"\D", "", text):
            self._callback_given = True
        asked = frozenset(what for what, pattern in _ASKS.items() if pattern.search(text))
        if "?" in text:
            for what in asked:  # count each question once per restaurant turn (run 3: asked five times, never answered)
                if self._asked_at.get(what) != self._restaurant_lines:
                    self._asked_at[what] = self._restaurant_lines
                    self._asks[what] = self._asks.get(what, 0) + 1
        if asked:
            exists = bool(_EXISTS.search(text)) and not re.search(r"\d|includ", text, re.I)
            self._asked = asked if exists else frozenset()
        house_and_street = re.sub(r"[^a-z0-9]", "", "".join(self.brief.delivery_address.split(",")[:2]).lower())
        if house_and_street and house_and_street in re.sub(r"[^a-z0-9]", "", text.lower()):
            self._address_given = True

    def hear(self, text: str) -> None:
        """Record every amount in a line the restaurant said (cumulative for the call)."""
        if self.brief.menu_mode:
            self._menu.restaurant_said(text)
        self._heard |= amounts_in(text)
        if self._options_asked_at == self._restaurant_lines and self._filler_answers < MAX_FILLER_ANSWERS and _no_answer_yet(text):
            self._filler_answers += 1
            self._options_asked_at += 1  # the question is still open
        self._restaurant_lines += 1
        self._lines.append(text)
        self._said_none |= none_said_in(text)
        if self._asked and _bare_no(text):
            # A bare "no" answers what the agent just asked; to a combined question it does not tell the delivery fee
            # (spec 002 FR-011, spec 004 FR-014): the agent must ask for the fee on its own.
            self._said_none |= self._asked if len(self._asked) == 1 else self._asked - {"delivery fee"}
        self._asked = frozenset()  # one restaurant line answers one question

    def _ungrounded(self, value: Decimal, what: str) -> ToolResult | None:
        """A refusal if the restaurant has not said this value (spec 004); zero is not checked."""
        if not self._listen:
            return None
        if value == 0:
            if what in _NONE_SAID and what not in self._said_none:
                return ToolResult(False, f"Refused: the restaurant has not said there is no {what}. Ask them whether there is a {what}, then record exactly what they say.")
            return None
        if value in self._heard:
            return None
        return ToolResult(False, f"Refused: the restaurant has not said {_fmt(value)}. Do not work out prices or totals yourself. Ask them to repeat the {what}, then record exactly what they say.")

    def _agreed_to_total_line(self, quoted: Decimal) -> bool:
        """After the bot said the code's total ("I make it 750 ..."), the restaurant agreed without repeating it ("Yes,
        that's right, sorry"): that total counts as said, unless they named another amount since (review 2026-12-06)."""
        if not self._listen or self._mismatch_at is None or self._restaurant_lines <= self._mismatch_at:
            return False
        if not self.cart_total_known() or quoted != self.cart_total():
            return False
        since = self._lines[self._mismatch_at:]
        if any(a >= 10 and a != quoted for line in since for a in amounts_in(line)):
            return False
        return any(_AGREED.search(line) for line in since)

    def _told_quantity(self, name: str, quantity: int) -> bool:
        """Whether an agent line said this quantity of the item ("two chicken biryanis", "2 orders of biryani")."""
        word = _NUMBER_WORDS.get(quantity, "")
        count = rf"(?:{quantity}|{word})" if word else str(quantity)
        if quantity == 1:
            count = r"(?:1|one|a|an)"  # "I'd like a chicken karahi" (pre-mortem 2026-12-01)
        last = re.escape(name.split()[-1].lower())
        pattern = re.compile(rf"\b{count}(?:\s*x)?\s+(?:[a-z]+\s+){{0,3}}{last}(?:s|es)?\b", re.I)
        return any(pattern.search(line) for line in self._agent_lines)

    def _before_over_budget(self, key: frozenset[str], name: str, line, price: Decimal) -> ToolResult | None:
        """What to do before an over-budget refusal that could end the call (spec 008 FR-005, then FR-003)."""
        if self._listen and line is not None and not line.optional and not self._told_quantity(name, line.quantity):
            asked = self._order_asked.get(key)
            if asked is None or self._restaurant_lines <= asked:
                self._order_asked[key] = self._restaurant_lines
                return ToolResult(False, (
                    f"Refused: you have not told the restaurant your order ({line.quantity} x {name}) yet, so the amounts it gave "
                    "may be for something else. Do not decide anything about the budget yet and do not record this price: tell them "
                    f"you would like {line.quantity} x {name}, ask for the price and the total, then record what they say."
                ))
        return self._unclear_unit_price(key, name, price)

    def _unclear_unit_price(self, key: frozenset[str], name: str, price: Decimal) -> ToolResult | None:
        """Spec 008 FR-003: a question to ask instead of quitting over budget on an amount that may be a total.

        Only in a live call, and only until the restaurant has spoken after the question was given."""
        if not self._listen:
            return None
        lines = [line for line in self._lines if price in amounts_in(line)]
        if any(_PER_ONE.search(line) or (not _TOTAL_TALK.search(line) and (_ONE.search(line) or key <= normalise(line))) for line in lines):
            return None
        asked = self._unit_asked.get((key, price))
        if asked is not None and self._restaurant_lines > asked:
            return None
        self._unit_asked[(key, price)] = self._restaurant_lines
        return ToolResult(False, (
            f"Refused: the restaurant has not made clear whether {_fmt(price)} PKR is the price of one {name} or a total. "
            f"At that price the order would be over your budget, so do not decide anything yet and do not record it. Ask them: "
            f"'Is {_fmt(price)} for one {name}, or for the whole order?' If it is a total, record no price from it "
            "(add the item without a price) and confirm with their total."
        ))

    def _minutes_said(self) -> set[Decimal]:
        """Every delivery time, in minutes, the restaurant's lines could mean (amounts, and hours x 60)."""
        out: set[Decimal] = set()
        start = self.brief.call_time or self.now
        for line in self._lines:
            out |= amounts_in(line)
            for m in _HOURS.finditer(line):  # "2 hours", "two and a half hours": not any small number on the line (run 4)
                hours = Decimal(_HOUR_WORDS.get(m.group(1).lower(), 0) or m.group(1))
                out.add(hours * 60 + (30 if m.group(2) else 0))
            out |= {minutes for pattern, minutes in _HOUR_PHRASES if pattern.search(line)}
            for m in _CLOCK.finditer(line):  # "by nine PM", "by 8:45": minutes from the call's start
                hour = int(_HOUR_WORDS.get(m.group(1).lower(), 0) or m.group(1))
                minute = int(m.group(2) or 0)
                marker = (m.group(3) or "").lower().replace(".", "")
                if marker == "am" and hour == 12:
                    hour = 0
                elif marker != "am" and hour < 12 and (marker == "pm" or start.hour >= 12):
                    hour += 12  # an evening call: "by nine" is 21:00
                if hour > 23 or minute > 59:
                    continue
                clock = start.replace(hour=hour, minute=minute, second=0, microsecond=0)
                delta = int((clock - start).total_seconds() // 60)
                if delta > 0:
                    out.add(Decimal(delta))
        return out

    def _budget_refused(self) -> bool:
        """Whether a tool has refused something as over the budget (then the brief's substitutes are the way out)."""
        return any(not e.ok and _OVER_BUDGET.search(e.message) for e in self.events)

    def _preferred_substitute(self, line, name: str) -> str | None:
        """A substitute listed before `name` that the bot should ask for first: not said unavailable, not refused as
        over budget, and not in the cart (scored run 8 sold_out_substitute: the brief's order is a preference)."""
        subs = [normalise(s) for s in line.substitutes]
        if not self._listen or normalise(name) not in subs:
            return None
        in_cart = {normalise(i.name) for i in self.items}
        for earlier in line.substitutes[: subs.index(normalise(name))]:
            key = normalise(earlier)
            over_budget = any(
                e.tool in ("add_item", "set_price") and not e.ok and normalise(str(e.args.get("name", ""))) == key
                and ("over the budget" in e.message or e.message.startswith(MENU_OVER_BUDGET))  # fixed / menu text
                for e in self.events
            )
            if key not in in_cart and not over_budget and not self._said_unavailable(earlier):
                return earlier
        return None

    def _said_unavailable(self, name: str) -> bool:
        """Whether a restaurant sentence or clause says this item (its dish word) is sold out or not available.
        Judged per clause: in "biryani is finished today. We have karahi" karahi is offered, not sold out (2026-12-05)."""
        dish = normalise(name.split()[-1])
        return any(mentions_unavailable(part) and dish <= normalise(part)
                   for line in self._lines for part in clauses(line))

    def _call_status(self) -> str:
        """What is known and what is still needed before confirming (scored run 2, 20261202-151314: the bot asked about
        the fee, tax and minimum three times after recording them). Said after a fee or minimum is recorded."""
        facts = (("delivery fee", self._fee_known), ("tax", self._tax_known), ("minimum order", self._minimum_known))
        known = [label for label, k in facts if k]
        missing = [label for label, k in facts if not k]

        def join(words: list[str], word: str = "and") -> str:
            return words[0] if len(words) == 1 else ", ".join(words[:-1]) + f" {word} " + words[-1]

        if not missing:
            out = " You know the delivery fee, tax and minimum order now: do not ask about them again."
        else:
            out = f" Do not ask about the {join(known, 'or')} again; still need: {join(missing)}." if known else ""
        if self._listen and not (self._address_given and self._callback_given):
            out += " Before confirming, give your delivery address and callback number."
        return out

    def _order_not_said(self) -> bool:
        """Live only: the agent has not yet said any item of its brief with its quantity (Saif's browser call 2026-12-06:
        he opened by listing items; the bot recorded its biryani and only ever asked for the raita)."""
        return self._listen and not any(
            self._told_quantity(n, ln.quantity) for ln in self.brief.wanted for n in (ln.item, *ln.substitutes))

    def _order_line(self, added_line, added_name: str) -> str:
        """The whole order as one line to say: the item just added under the name it was added (a substitute), the
        others as in the brief, without items the restaurant said are unavailable."""
        parts = []
        for ln in self.brief.wanted:
            name = added_name if ln is added_line else ln.item
            if ln is added_line or not self._said_unavailable(ln.item):
                parts.append(f"{_NUMBER_WORDS.get(ln.quantity, str(ln.quantity))} {name}")
        order = parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"
        return f"I'd like {order} for delivery, please."

    def _reminders(self, line, name: str) -> str:
        """What to say next after an add: the whole order line until it has been said, else the per-item reminders."""
        if self._order_not_said():
            # "once": "before anything else" made the bot say the line again a turn later (scored run 13 happy_path).
            return f' You have not told the restaurant your order yet: say exactly "{self._order_line(line, name)}", once.'
        return self._quantity_reminder(line, name) + self._optional_reminder(line)

    def _quantity_reminder(self, line, name: str) -> str:
        """A nudge, not a refusal (run 2: "chicken karahi will be fine" with no number; the restaurant priced one)."""
        if not self._listen or line.optional or self._told_quantity(name, line.quantity):
            return ""
        return f" If you have not said the number, tell the restaurant you want {line.quantity} x {name}."

    def _optional_reminder(self, line) -> str:
        """After a required item is added: the brief's optional items not yet tried (scored run 9: 3 of 11 calls
        never asked for the raita that fitted the budget; one turned it down when offered)."""
        if not self._listen or line.optional:
            return ""
        tried = {normalise(str(e.args.get("name", ""))) for e in self.events if e.tool in ("add_item", "set_price")}
        todo = [f"{ln.quantity} x {ln.item}" for ln in self.brief.wanted
                if ln.optional and not self._filled(ln.item) and normalise(ln.item) not in tried
                and not self._said_unavailable(ln.item)]
        if not todo:
            return ""
        return (f" Your brief also wants {' and '.join(todo)} if it fits the budget: ask for it too (or accept it if they offer it), "
                f"and add it with the price they say; the tool will tell you if it does not fit.")

    def _order_text(self) -> str:
        return ", ".join(f"{i.quantity} x {i.name}" for i in self.items)

    def _sum_line(self) -> str:
        """The cart's sum as a person says it: "two chicken biryani at 300, raita 50 and delivery 100" (2026-12-06)."""
        parts = [
            f"{_NUMBER_WORDS.get(i.quantity, str(i.quantity))} {i.name} at {_say(i.unit_price_pkr)}" if i.quantity > 1
            else f"{i.name} {_say(i.unit_price_pkr)}"
            for i in self.items
        ]
        parts += [f"{label} {_say(fee)}" for label, fee in (("delivery", self.delivery_fee_pkr), ("tax", self.tax_pkr)) if fee > 0]
        return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"

    def _mismatch_hint(self, quoted: Decimal) -> str:
        """Spec 008 FR-001, said aloud: a sentence for when the restaurant's total is a fee counted twice, or what the
        cart would cost with one item at another quantity; else "". Every price and fee is known when this is called."""
        gap = quoted - self.cart_total()
        # The simulator's most common slip is a fee counted twice; it can look like one more item (Rs 2250 for a
        # Rs 2100 order is the delivery fee twice, and also 2 x raita: replay of 20261130-134155 and others).
        twice = next((label for label, fee in (("delivery fee", self.delivery_fee_pkr), ("tax", self.tax_pkr)) if fee and gap == fee), None)
        fits = []
        for item in self.items:
            count = gap / item.unit_price_pkr
            if count == count.to_integral_value() and 0 <= item.quantity + count <= 3 * item.quantity + 10:
                fits.append((item, item.quantity + count))
        # Name a cause only when exactly one fits; with two, the sum lets the restaurant find it (no spoken guess).
        if twice and not fits:
            return f" I think the {twice} was counted twice."
        if twice or len(fits) != 1:
            return ""
        item, theirs = fits[0]
        if theirs == 0:
            return f" I think the {item.name} was left out."
        want = f"{_NUMBER_WORDS.get(item.quantity, str(item.quantity))} {item.name}"
        return f" I only want {want}." if theirs > item.quantity else f" I want {want}."  # "only" only if they charged more

    def _total_line(self, quoted: Decimal) -> str:
        """The refusal for a wrong total: the code's own total and sum, as a line to say (Saif's browser call
        20261206-165203: the bot could not say a total, so it went round in circles before giving up)."""
        total = _say(self.cart_total())
        line = f"I make it {total}: {self._sum_line()}. Could you check?{self._mismatch_hint(quoted)}"
        return (
            f"Refused: the restaurant's total (Rs {_fmt(quoted)}) does not match the prices and fees it gave, which add up "
            f'to Rs {total}. Say exactly: "{line}" Then record only what they say: if they agree, confirm with Rs {total}; '
            "if they change a price, record it with set_price and price_corrected=true, or a fee, record it with set_fees "
            "and corrected=true, then confirm again. "
            "Do not change your order or the fees to make the totals match."
        )

    def _stated_total(self) -> Decimal:
        """The cart total at the prices the restaurant last stated (a refused over-budget price included: FR-015)."""
        items = Decimal(0)
        for item in self.items:
            locked = self._price_lock.get(normalise(item.name))
            items += item.quantity * (locked[1] if locked else item.unit_price_pkr)
        return items + self.delivery_fee_pkr + self.tax_pkr

    def _gives_up_without_replan(self) -> bool:
        """Menu mode: the last over-budget refusal said to re-plan and plan_order has not been tried since (once per call)."""
        if not self.brief.menu_mode or self._replan_refused:
            return False
        for event in reversed(self.events):
            if event.tool == "plan_order":
                return False
            if not event.ok and event.message.startswith(MENU_OVER_BUDGET):
                return True
        return False

    # Menu mode, live: before giving up over the budget, ask the restaurant once for other options.

    @property
    def options_question(self) -> str:
        avoid = [words[0] for words in self.brief.never.values() if words]
        what = f"anything without {' or '.join(avoid)}" if 1 <= len(avoid) <= 3 else "anything else"
        return f"Do you have {what}, or anything cheaper?"

    def _plan_trouble(self) -> bool:
        """The last plan, or the budget under it, was refused with a way out, and no plan was accepted since."""
        for event in reversed(self.events):
            if event.tool == "plan_order" and event.ok:
                return False
            if not event.ok and _LAST_RESORT in event.message:
                return True
        return False

    def _options_settled(self) -> bool:
        """Asked, and the restaurant has spoken since. Once is enough for the call: whatever it then offered may not
        fit either, and the agent must be able to end."""
        if not (self._listen and self.brief.menu_mode):
            return True
        return self._options_asked_at is not None and self._restaurant_lines > self._options_asked_at

    @property
    def waiting_for_options(self) -> bool:
        """The question was asked (or is being said) and the restaurant has not answered yet."""
        return self._restaurant_lines in (self._options_asked_at, self._options_sent_at)

    def _give_up(self) -> str:
        """How a menu-mode refusal says to give up: the question first, the goodbye once it was answered."""
        if self._options_settled():
            return END_OVER_BUDGET
        return f'ask the restaurant once, exactly: "{self.options_question}" and wait for their answer'

    def allowed_to_say(self, sentence: str) -> str:
        """The sentence the agent may say: the over-budget goodbye becomes the question until it was answered."""
        if _same_words(sentence, _GOODBYE_FIRST):
            self._goodbye_held = False
            if self._options_settled() or self.state != "open":
                return sentence
            if self.waiting_for_options:
                self._goodbye_held = True
                return ""
            if self._goodbyes_replaced >= MAX_OPTIONS_HOLDS:
                return sentence
            self._goodbye_held = True
            self._goodbyes_replaced += 1
            self._options_sent_at = self._restaurant_lines
            return self.options_question
        if self._goodbye_held and _same_words(sentence, _GOODBYE_LAST):
            return ""
        self._goodbye_held = False
        return sentence

    def _ask_options_first(self) -> ToolResult | None:
        """The refusal of an end_call that gives up over the budget before the question was asked and answered."""
        if self._options_settled() or not self._plan_trouble() or self._ends_held >= MAX_OPTIONS_HOLDS:
            return None
        self._ends_held += 1
        if self.waiting_for_options:
            return ToolResult(False, "Refused: you have just asked what else they have. Wait for their answer.")
        return ToolResult(False, f'Refused: before you give up, ask the restaurant once, exactly: "{self.options_question}" '
                                 "Then plan again with what they offer; if nothing fits, end the call.")

    def _gives_up_too_early(self) -> bool:
        """Spec 008 FR-002: a live call's order is complete, priced, within budget and above any minimum, and
        confirm_order was never tried (minimum_reachable 20261201-152329 a2, 20261130-123359)."""
        return (
            self._listen
            and not self._give_up_refused
            and bool(self.items)
            and not self.missing_lines()
            and not self._has_unpriced()
            and self._fee_known and self._tax_known and self._minimum_known
            and not self._below_minimum()
            and self._stated_total() <= self.brief.budget_pkr
            and not any(e.tool == "confirm_order" for e in self.events)
        )

    def _items_total(self) -> Decimal:
        """Food subtotal of the priced items (unpriced items add nothing: see _has_unpriced)."""
        return sum((i.quantity * i.unit_price_pkr for i in self.items if i.unit_price_pkr is not None), Decimal(0))

    @property
    def fees_set(self) -> bool:
        """Whether set_fees has ever succeeded (otherwise the fee and tax are unknown, not 0)."""
        return self._fees_set

    def _has_unpriced(self) -> bool:
        return any(i.unit_price_pkr is None for i in self.items)

    def _stated_floor(self) -> Decimal:
        """What is known plus, for unpriced cart items, the price the restaurant stated but that was refused
        as over budget (FR-015). The restaurant's total can be no lower than this."""
        stated = Decimal(0)
        for item in self.items:
            locked = self._price_lock.get(normalise(item.name))
            if item.unit_price_pkr is None and locked:
                stated += item.quantity * locked[1]
        return self.cart_total() + stated

    def cart_total_known(self) -> bool:
        """The cart total is only honest to sum when every item has a price and the fees were set."""
        return self._fees_set and not self._has_unpriced()

    def cart_total(self) -> Decimal:
        """Sum of what is known. Only the true cart total when cart_total_known()."""
        return self._items_total() + self.delivery_fee_pkr + self.tax_pkr

    def _total_conflict(self) -> str:
        """When the restaurant's last line states a total that differs from a fully known cart total within budget,
        say so (single-turn test of scored run 5: the bot gave up on the restaurant's Rs 2550 for its Rs 2400 cart)."""
        if not (self._listen and self._lines and self.cart_total_known()):
            return ""
        if self.missing_lines():
            return ""  # half the order is in the cart: their total is for all of it (live call 20261214-163124)
        last = self._lines[-1]
        if not re.search(r"\btotal", last, re.I):
            return ""
        total = self.cart_total()
        # the food subtotal said next to the right total is no conflict (scored run 7 minimum_reachable)
        known = {i.unit_price_pkr for i in self.items} | {self.delivery_fee_pkr, self.tax_pkr, self._items_total()}
        stated = sorted(a for a in amounts_in(last) if a >= 100 and a not in known and a != total)
        if not stated or total > self.brief.budget_pkr:
            return ""
        return (
            f" The restaurant said Rs {_fmt(stated[-1])}, but your order comes to {_fmt(total)} PKR, within your budget: "
            f"they may have your order wrong. Tell them your order ({self._order_text()}) and ask them to check the total; "
            "do not give up over this."
        )

    def _total_text(self) -> str:
        if self.cart_total_known():
            return f"Cart total is now {_fmt(self.cart_total())} PKR." + self._total_conflict()
        return f"Known so far: {_fmt(self.cart_total())} PKR; the full cart total is not known yet (an item has no price or the fees are not recorded)."

    def _filled(self, line_item: str) -> int:
        return sum(i.quantity for i in self.items if i.line_item == line_item)

    def _below_minimum(self) -> bool:
        # False while anything is unpriced: the shortfall cannot be judged then, and confirm_order
        # enforces the minimum itself (it refuses until every item has a price).
        return self.minimum_order_pkr is not None and not self._has_unpriced() and self._items_total() < self.minimum_order_pkr

    def _minimum_hint(self) -> str:
        """Tell the bot exactly what to add to reach the minimum ('' if there is no shortfall)."""
        if not self._below_minimum() or (self.brief.menu_mode and not self._planned):  # no plan: nothing to judge yet
            return ""
        food = self._items_total()
        shortfall = self.minimum_order_pkr - food
        head = f"The food is {_fmt(food)} PKR, {_fmt(shortfall)} PKR short of the {_fmt(self.minimum_order_pkr)} PKR minimum"
        if self.missing_lines():
            return f" The {_fmt(self.minimum_order_pkr)} PKR minimum still applies (food is {_fmt(food)} PKR): fill the required items from your brief first, then check it again."
        optional = {line.item for line in self.brief.wanted if line.optional}
        best = None
        for item in self.items:
            n = ceil(shortfall / item.unit_price_pkr)
            cost = n * item.unit_price_pkr
            if self.cart_total() + cost > self.brief.budget_pkr:
                continue
            key = (item.line_item not in optional, cost)
            if best is None or key < best[0]:
                best = (key, item, n, cost)
        budget = self.brief.budget_pkr
        if best is None and self.brief.menu_mode:
            return " " + self._menu_minimum_text()  # another plan may reach it (reviewer probe after f6c55b5)
        if best is None:
            in_cart = {i.line_item for i in self.items}
            pending = [l.item for l in self.brief.wanted if l.optional and l.item not in in_cart]
            if pending:
                room = budget - self.cart_total()
                return (
                    f" {head}. Nothing in the cart covers it within budget, but {' or '.join(pending)} (optional) is not in the cart yet: "
                    f"ask its price and add enough of it, up to {_fmt(room)} PKR more within your {_fmt(budget)} PKR budget. "
                    "If its price doesn't fit in that room, end the call as not_ordered."
                )
            return f" {head}, and no addition fits within your {_fmt(budget)} PKR budget: end the call as not_ordered."
        _, item, n, cost = best
        tail = "" if self._fees_set else " Delivery fee and tax are not recorded yet, so ask about them."
        return f" {head}: ask the restaurant to add {n} more {item.name} ({_fmt(cost)} PKR) to reach it, and record it with add_item only after they agree.{tail}"

    def _never_hit(self, name: str) -> str | None:
        words = normalise(name)
        raw = re.findall(r"[a-z]+", name.lower())
        for rule, keywords in self.brief.never.items():
            for keyword in keywords:
                kw_words = normalise(keyword)
                if kw_words and kw_words <= words:
                    return rule
                # Menu mode: the page's avoid words are free text, and dish names hide them ("nuts" in "walnut
                # brownie", "peanut butter cookie"), so each stem of 3+ letters also hits inside any dish word.
                # Over-blocking is the safe direction (final review #4). Fixed-mode briefs keep whole words.
                if (self.brief.menu_mode and kw_words and all(len(k) >= 3 for k in kw_words)
                        and all(any(k in w for w in raw) for k in kw_words)):
                    return rule
        return None

    def _optional_to_drop(self, overshoot: Decimal) -> str | None:
        """An optional cart item whose removal would cover the overshoot."""
        optional = {line.item for line in self.brief.wanted if line.optional}
        for item in self.items:
            if item.line_item in optional and item.unit_price_pkr is not None and item.quantity * item.unit_price_pkr >= overshoot:
                return item.name
        return None

    def _unused_substitutes(self, line, exclude: str = "") -> list[str]:
        in_cart = {normalise(i.name) for i in self.items} | {normalise(exclude)}
        return [s for s in line.substitutes if normalise(s) not in in_cart]

    def _substitutes_then_goodbye(self, lines, exclude: str = "") -> str:
        """After optional items: listed substitutes, then the exact goodbye line (spec 003 FR-004).

        Only given once no optional item can be dropped: with the line in the prompt, the bot used it
        instead of dropping the optional raita (20261128-160901, 20261128-161948 price_drop_optional).
        """
        subs = [s for ln in lines for s in self._unused_substitutes(ln, exclude)]
        if subs:
            return f" Otherwise you may ask for {' or '.join(subs)} instead. If nothing fits, {END_OVER_BUDGET}."
        return f" You may ask once for a cheaper price. If they cannot lower it, {END_OVER_BUDGET}."

    def _total_only_way_out(self) -> str:
        """The next step after an over-budget total-only quote: drop an optional item, else substitutes then goodbye."""
        optional = {line.item for line in self.brief.wanted if line.optional}
        drop = next((i.name for i in self.items if i.line_item in optional), None)
        if drop:
            return f" Drop the optional item '{drop}' (remove_item) and ask the restaurant for the new total."
        lines = [ln for ln in self.brief.wanted if not ln.optional and any(i.line_item == ln.item for i in self.items)]
        return " Never ask for fewer than your brief's quantities." + self._substitutes_then_goodbye(lines)

    def _total_within_budget_said(self, new_total: Decimal, price: Decimal) -> Decimal | None:
        """An amount in the restaurant's last lines that could be its total for the order and fits the budget, while
        `price` would put the order over it (live test 2026-12-04 of scored run 6 price_drop_optional: '1300 for one'
        but 'two are Rs 2450 with delivery'). None when there is none, or when this was already pointed out once."""
        if not self._listen or self._quote_conflict_noted:
            return None
        floor = self.delivery_fee_pkr + self.tax_pkr
        skip = {price, self.minimum_order_pkr} | {i.unit_price_pkr for i in self.items}
        found = [
            amount
            for line in self._lines[-3:]
            for amount in amounts_in(line)
            # more than half the over-budget total: a whole-order total, not another item's price ("raita is Rs 200")
            if amount >= 100 and floor < amount <= self.brief.budget_pkr and new_total / 2 < amount < new_total and amount not in skip
        ]
        return max(found, default=None)

    def _replan_text(self, total: Decimal, drop: str | None = None) -> str:
        """Menu mode's way out of an over-budget refusal: a new plan, the goodbye only if nothing offered fits. The
        fixed-list text ("never ask the restaurant for fewer ... goodbye") made the agent give up on a plan it had
        chosen itself before it knew the fees (scored run 20261210-044437 menu_bundu_khan)."""
        text = (f"{MENU_OVER_BUDGET.removeprefix('Refused: ')} of Rs {_say(self.brief.budget_pkr)} with the delivery fee and tax "
                f"(Rs {_say(total)} so far).")
        if drop:
            text += f" Dropping the optional item '{drop}' (remove_item) would make room."
        return text + (" Call plan_order again with fewer or cheaper items the restaurant offered; only if nothing "
                       f"they offered fits, {self._give_up()}.")

    def _over_budget(self, what: str, new_total: Decimal, line=None, exclude: str = "", price: Decimal | None = None) -> ToolResult:
        budget = self.brief.budget_pkr
        msg = (
            f"Refused: {what} would bring the all-in total (items, delivery fee "
            f"and tax) to {_fmt(new_total)} PKR, over the budget of {_fmt(budget)} PKR."
        )
        drop = self._optional_to_drop(new_total - budget)
        if drop:
            msg += f" Dropping the optional item '{drop}' (remove_item) would make room."
        # Quantities never go down: after optional items, the only way out is a listed substitute.
        if line is not None and line.optional:
            # An optional item that does not fit: drop it, the order goes on (live runs 20261128-172654, 20261130-122510).
            in_cart = bool(exclude) and any(normalise(i.name) == normalise(exclude) for i in self.items)
            advice = "remove it (remove_item) and carry on" if in_cart else "skip it and carry on"
            return ToolResult(False, msg + f" '{exclude or line.item}' is optional: {advice} with the rest of your order.")
        if price is not None and (said := self._total_within_budget_said(new_total, price)) is not None:
            self._quote_conflict_noted = True
            return ToolResult(False, msg.split(" Dropping the optional")[0] + (
                f" But the restaurant also said Rs {_fmt(said)}, which is within your budget: if that is their total for your order, "
                f"it does not fit {_fmt(price)} each. Do not give up yet: ask them which is right, for example 'Is it {_fmt(price)} "
                f"for one, or Rs {_fmt(said)} for the whole order?' Do not state a total yourself."
            ))
        if self.brief.menu_mode:
            return ToolResult(False, "Refused: " + self._replan_text(new_total, drop))
        lines = [line] if line is not None else [
            ln for ln in self.brief.wanted if any(i.line_item == ln.item for i in self.items)
        ]
        # Spec 003 FR-001: the bot twice asked for fewer than its brief to fit the budget.
        needs = "; ".join(f"{ln.quantity} x {ln.item}" for ln in lines if not ln.optional)
        if needs:
            msg += f" Your brief needs {needs}: never ask the restaurant for fewer."
        if not drop:  # spec 003 FR-003/FR-004: the goodbye only once nothing optional can be dropped
            msg += self._substitutes_then_goodbye(lines, exclude)
        return ToolResult(False, msg)

    # -- tools -------------------------------------------------------------

    def plan_order(self, lines: list[PlanLine]) -> ToolResult:
        items = [
            {"name": ln.name, "quantity": ln.quantity, "unit_price_pkr": ln.unit_price_pkr, "optional": ln.optional,
             "substitutes": list(ln.substitutes) if isinstance(ln.substitutes, (tuple, list)) else ln.substitutes}
            if isinstance(ln, PlanLine) else ln
            for ln in lines
        ] if isinstance(lines, list) else lines
        return self._record("plan_order", {"items": items}, self._plan_order(lines))

    def _unknown_charges(self) -> list[str]:
        """Which of the delivery fee, tax and minimum order are still unknown (confirm_order and, in menu mode,
        plan_order need them)."""
        unknown = [label for label, known in (("delivery fee", self._fee_known), ("tax", self._tax_known), ("minimum order", self._minimum_known)) if not known]
        # Asked in two restaurant turns and still not answered (the restaurant spoke after the second ask): the
        # restaurant's own total is enough (scored run 3, 20261202-160144: price_drop_optional ignored the tax and minimum
        # question five times; terse_staff answered every combined fee question with a bare "no.").
        return [u for u in unknown if not (self._asks.get(u, 0) >= 2 and self._restaurant_lines > self._asked_at.get(u, 0))]

    def _unclear_price(self, name: str) -> str:
        """The way out for an item whose price was asked about, or refused as unheard, in two restaurant replies."""
        key = normalise(name)
        replies = set(self._price_unclear.get(key, ()))
        replies |= {at + 1 for at, words in self._price_asks if key <= words and self._restaurant_lines > at}
        if len(replies) < 2:
            return ""
        return (f" If they cannot give a clear price for one {name}, plan with other dishes they priced; if none fits, "
                f'say exactly "{NO_PRICES_GOODBYE}" and end the call as not_ordered.')

    def _unheard_price(self, price: Decimal) -> str | None:
        refusal = self._ungrounded(price, "price")
        return refusal.message if refusal else None

    def _plan_order(self, lines: list[PlanLine]) -> ToolResult:
        """Menu mode: the checked plan becomes brief.wanted, and the rules below run on it as on a fixed brief."""
        if not self.brief.menu_mode:
            return ToolResult(False, FIXED_ORDER)
        if self.state != "open":
            return _closed(self.state, "the order")
        if self._listen and isinstance(lines, list):  # a price the restaurant has not said: unclear in this reply
            for ln in lines:
                price = getattr(ln, "unit_price_pkr", None)
                if (isinstance(ln, PlanLine) and isinstance(ln.name, str) and isinstance(price, Decimal)
                        and price.is_finite() and price > 0 and self._ungrounded(price, "price")):
                    self._price_unclear.setdefault(normalise(ln.name), set()).add(self._restaurant_lines)
        refusal = plan_refusal(lines, self._menu, self.brief.budget_pkr, self._never_hit, self._unheard_price,
                               self._price_lock, fees=self.delivery_fee_pkr + self.tax_pkr,
                               minimum=self.minimum_order_pkr,
                               unknown=self._unknown_charges() if self._listen else None,  # live calls: prices and fees first
                               give_up=self._give_up(), unclear=self._unclear_price)
        repeated, self._last_plan_refusal = refusal is not None and refusal == self._last_plan_refusal, refusal
        if refusal:
            # The same refusal twice in a row: the agent is looping (scored run 20261213-161822 menu_sold_out_replan:
            # one refusal 13 times, until the LLM failed for good).
            return ToolResult(False, refusal + (f" {SAME_PLAN_REFUSAL}" if repeated else ""))
        before = {normalise(ln.item): ln.quantity for ln in self.brief.wanted}  # the previous plan, if any
        was_line = {id(item): normalise(item.line_item) for item in self.items}
        self.brief = self.brief.model_copy(update={"wanted": [
            WantedLine(item=ln.name, quantity=ln.quantity, substitutes=list(ln.substitutes), optional=ln.optional)
            for ln in lines
        ]})
        self._planned = True
        for ln in lines:
            if ln.unit_price_pkr is not None:
                self._price_lock[normalise(ln.name)] = (ln.name, ln.unit_price_pkr)  # as add_item would lock it
        dropped = []
        for item in list(self.items):  # a re-plan: cart items no longer in the plan go
            matched = match_line(self.brief, item.name)
            if matched is None:
                self.items.remove(item)
                dropped.append(item.name)
            else:
                item.line_item = matched[0].item
        lowered = []
        for ln in self.brief.wanted:
            # A re-plan with a lower quantity than the previous plan: the cart comes down to it (prices kept). Not
            # otherwise, so a minimum-order top-up above the plan stays.
            in_line = [i for i in self.items if i.line_item == ln.item]
            previous = before.get(normalise(ln.item), max((before.get(was_line[id(i)], 0) for i in in_line), default=0))
            over = self._filled(ln.item) - ln.quantity if ln.quantity < previous else 0
            for item in reversed(in_line):
                if over <= 0:
                    break
                cut = min(over, item.quantity)
                item.quantity -= cut
                over -= cut
                lowered.append(f"{item.quantity} x {item.name}")
                if item.quantity == 0:
                    self.items.remove(item)
        order = ", ".join(f"{ln.quantity} x {ln.name}" for ln in lines if not ln.optional)
        optional = ", ".join(f"{ln.quantity} x {ln.name}" for ln in lines if ln.optional)
        message = f"Plan accepted. Your order is now: {order}" + (f" (optional: {optional})" if optional else "") + "."
        # What is already in the cart (after the re-plan's reconciliation) and what is still to add (live call
        # 20261210-141442: after a re-plan the agent added the item it already had again).
        if self.items:
            message += f" Already in your cart: {', '.join(f'{i.quantity} x {i.name}' for i in self.items)}."
        to_add = [f"{ln.quantity - self._filled(ln.item)} x {ln.item}" + (" (optional)" if ln.optional else "")
                  for ln in self.brief.wanted if self._filled(ln.item) < ln.quantity]
        message += f" Add with add_item: {', '.join(to_add)}." if to_add else " Nothing more to add."
        message += " Say your whole order to the restaurant once."
        if dropped:
            message += f" Removed from the cart, as no longer in your plan: {', '.join(dropped)}."
        if lowered:
            message += f" Lowered in the cart to match your plan: {', '.join(lowered)}."
        return ToolResult(True, message)

    def add_item(self, name: str, quantity: int, unit_price_pkr: Decimal | None = None, price_corrected: bool = False) -> ToolResult:
        args = {"name": name, "quantity": quantity, "unit_price_pkr": unit_price_pkr, "price_corrected": price_corrected}
        return self._record("add_item", args, self._add_item(name, quantity, unit_price_pkr, price_corrected))

    def _add_item(self, name: str, quantity: int, price: Decimal | None, corrected: bool = False) -> ToolResult:
        if self.state != "open":
            return _closed(self.state, "the cart")
        if refusal := self._plan_first():
            return refusal
        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 1:
            return ToolResult(False, "Refused: quantity must be a whole number of at least 1. Ask the restaurant how many they mean.")
        if price is not None and (not isinstance(price, Decimal) or not price.is_finite() or price <= 0):
            return ToolResult(False, "Refused: the unit price must be a number greater than zero. Ask the restaurant to repeat the price per unit, or add the item without a price if they only give a total.")
        if price is not None and (refusal := self._ungrounded(price, "price")):
            return refusal

        matched = match_line(self.brief, name)
        if matched is None:
            wanted = ", ".join(line.item for line in self.brief.wanted)
            return ToolResult(False, f"Refused: '{name}' is not in your brief, so you may not order it. You may only order: {wanted} (or their listed substitutes). Ask for one of those instead.")
        line, _is_substitute = matched

        rule = self._never_hit(name)
        if rule:
            return ToolResult(False, f"Refused: '{name}' breaks your '{rule}' rule. Do not order it; ask for another allowed item or substitute.")
        if self._listen and _is_substitute and not self._said_unavailable(line.item) and not self._budget_refused():
            # Brief substitutes are "if unavailable" (2026-12-06: the bot took karahi because the restaurant mentioned it).
            ask = (f' You have not told the restaurant your order yet: say exactly "{self._order_line(None, "")}", once.'
                   if self._order_not_said() else "")
            return ToolResult(False, (
                f"Refused: {name} is a substitute for {line.item}, and the restaurant has not said {line.item} is unavailable. "
                f"Ask for {line.quantity} x {line.item}; take {name} only if they say {line.item} is not available.{ask}"
            ))
        if _is_substitute and (first := self._preferred_substitute(line, name)):
            return ToolResult(False, (
                f"Refused: your brief prefers {first} to {name}. Ask the restaurant for {line.quantity} {first} first. "
                f"Take {name} only if they say {first} is not available, or if {first} does not fit your budget "
                f"(add it with the price they say, and the tool will tell you)."
            ))

        key = normalise(name)
        locked = self._price_lock.get(key)
        if price is not None and locked and locked[1] != price and not corrected:
            return ToolResult(False, f"Refused: The restaurant already said {locked[0]} is {_fmt(locked[1])} PKR. Do not change prices to make a total match. Ask the restaurant to read out each item's price; if they clearly say the price changed, call add_item with price_corrected=true.")
        existing = next((i for i in self.items if normalise(i.name) == key), None)
        # The price used for this add: the one given, else the one already recorded for this item (may be None).
        eff = price if price is not None else (existing.unit_price_pkr if existing else None)
        if eff is None and locked:
            eff = locked[1]  # the restaurant already stated this item's price (runs 20261130-123359, 20261129-160325)
        reprice = Decimal(0)
        if existing and price is not None:
            reprice = existing.quantity * (price - (existing.unit_price_pkr or Decimal(0)))

        filled = self._filled(line.item)
        if filled + quantity > line.quantity:
            if self.minimum_order_pkr is not None and (eff is None or self._has_unpriced()):
                return ToolResult(False, f"Refused: your brief wants {line.quantity} x {line.item} and {filled} are already in the cart, and a {_fmt(self.minimum_order_pkr)} PKR minimum order applies, but an item has no price yet so the food subtotal is unknown. Ask the restaurant for each item's price to check the minimum order (set_price), then add at most what the minimum needs.")
            if not self._below_minimum():
                room = line.quantity - filled
                advice = f"Add at most {room}." if room > 0 else "It is full: do not add more."  # never "at most -2" (20261129-164144)
                return ToolResult(False, f"Refused: your brief wants {line.quantity} x {line.item} and {filled} are already in the cart, so adding {quantity} more goes over. {advice}")
            room = max(0, line.quantity - filled)
            # No top-up past the order while another required line is missing or short: fill the order first (live
            # call 20261210-141442: tikka topped up before the planned malai boti, which then went over budget).
            short = [f"{ln.quantity - self._filled(ln.item)} x {ln.item}" for ln in self.brief.wanted
                     if ln.item != line.item and not ln.optional and self._filled(ln.item) < ln.quantity]
            if short:
                first = (f"your order already has {filled} x {line.item}" if room == 0 else
                         f"your order has {line.quantity} x {line.item} and {filled} are in the cart; add at most {room} now, and")
                return ToolResult(False, f"Refused: {first}{';' if room == 0 else ''} add the other items of your order first ({', '.join(short)}).")
            extra = quantity - room
            shortfall = self.minimum_order_pkr - self._items_total()
            cap = ceil(shortfall / eff)
            if extra > cap:
                return ToolResult(False, f"Refused: the food subtotal is only {_fmt(shortfall)} PKR short of the {_fmt(self.minimum_order_pkr)} PKR minimum, so at most {cap} extra x {name} (beyond your brief's {line.quantity} x {line.item}) are needed. Add at most {room + cap} now. If the restaurant counted more than you asked for, do not change your order to match: tell them you want {filled + room + cap} x {name} in total.")

        # Budget: only what is known. An unpriced add costs nothing we can count yet.
        new_total = self.cart_total() + reprice + (quantity * eff if eff is not None else Decimal(0))
        if price is not None and new_total > self.brief.budget_pkr and (ask := self._before_over_budget(key, name, line, price)):
            return ask  # before the lock: a total misread as a unit price must not be locked (spec 008 FR-003/FR-005)
        if price is not None:
            # Lock the stated price before the budget check (FR-015): an over-budget price is still the
            # price, and must not be replaced by one worked out from the budget.
            self._price_lock[key] = (name, price)
        if new_total > self.brief.budget_pkr:
            return self._over_budget(f"adding {quantity} x {name}", new_total, line, name, price)

        if existing:
            existing.unit_price_pkr = eff
            existing.quantity += quantity
        else:
            self.items.append(CartItem(name, line.item, quantity, eff))
        if eff is None:
            return ToolResult(True, f"Added {quantity} x {name} with no price recorded (the restaurant has not given one). Do not guess a price: if they only give a total, confirm with their total." + self._minimum_hint() + self._reminders(line, name))
        return ToolResult(True, f"Added {quantity} x {name} at {_fmt(eff)} PKR each. " + self._total_text() + self._minimum_hint() + self._reminders(line, name))

    def set_price(self, name: str, unit_price_pkr: Decimal, price_corrected: bool = False) -> ToolResult:
        args = {"name": name, "unit_price_pkr": unit_price_pkr, "price_corrected": price_corrected}
        return self._record("set_price", args, self._set_price(name, unit_price_pkr, price_corrected))

    def _set_price(self, name: str, price: Decimal, corrected: bool = False) -> ToolResult:
        if self.state != "open":
            return _closed(self.state, "prices")
        if refusal := self._plan_first():
            return refusal
        if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
            return ToolResult(False, "Refused: the unit price must be a number greater than zero. Ask the restaurant to repeat the price per unit.")
        if refusal := self._ungrounded(price, "price"):
            return refusal
        key = normalise(name)
        item = next((i for i in self.items if normalise(i.name) == key), None)
        if item is None:
            in_cart = ", ".join(i.name for i in self.items) or "nothing yet"
            return ToolResult(False, f"Refused: '{name}' is not in the cart. The cart holds: {in_cart}. Add the item first (add_item).")
        locked = self._price_lock.get(key)
        if locked and locked[1] != price and not corrected:
            return ToolResult(False, f"Refused: The restaurant already said {locked[0]} is {_fmt(locked[1])} PKR. Do not change prices to make a total match. Ask the restaurant to read out each item's price; if they clearly say the price changed, call set_price with price_corrected=true.")
        old = item.unit_price_pkr
        new_total = self.cart_total() + item.quantity * (price - (old or Decimal(0)))
        brief_line = next(ln for ln in self.brief.wanted if ln.item == item.line_item)
        if new_total > self.brief.budget_pkr and (ask := self._before_over_budget(key, item.name, brief_line, price)):
            return ask  # spec 008 FR-003/FR-005, before the lock
        self._price_lock[key] = (item.name, price)  # locked even if refused as over budget below (FR-015)
        if new_total > self.brief.budget_pkr:
            optional = next((ln for ln in self.brief.wanted if ln.item == item.line_item and ln.optional), None)
            return self._over_budget(f"pricing {item.name} at {_fmt(price)} PKR each", new_total, optional, item.name, price)
        item.unit_price_pkr = price
        return ToolResult(True, f"Price recorded: {item.name} at {_fmt(price)} PKR each. " + self._total_text() + self._minimum_hint())

    def remove_item(self, name: str) -> ToolResult:
        return self._record("remove_item", {"name": name}, self._remove_item(name))

    def _remove_item(self, name: str) -> ToolResult:
        if self.state != "open":
            return _closed(self.state, "the cart")
        if refusal := self._plan_first():
            return refusal
        target = normalise(name)
        for item in self.items:
            if normalise(item.name) == target:
                line = next((ln for ln in self.brief.wanted if ln.item == item.line_item), None)
                if self._listen and line is not None and not line.optional and not self._said_unavailable(item.name):
                    return ToolResult(False, (
                        f"Refused: {item.name} is part of your brief ({line.quantity} x {line.item}); do not remove it unless the "
                        "restaurant says it is unavailable. If the restaurant's version of the order differs from yours, do not "
                        f"change your cart to match: tell them your order ({self._order_text()}) and ask for the total."
                    ))
                after = self._items_total() - item.quantity * (item.unit_price_pkr or Decimal(0))
                if (self._listen and self.minimum_order_pkr and not self._has_unpriced() and item.unit_price_pkr
                        and after < self.minimum_order_pkr and not self._said_unavailable(item.name)):  # sold out: may go
                    # Scored run 5 (20261203-171132): removed the raita the minimum needed and gave up; in 15 saved
                    # removals with a known minimum, all dropped the food below it and 12 ended in a failed call.
                    short = self.minimum_order_pkr - self._items_total()
                    want = item.quantity + (ceil(short / item.unit_price_pkr) if short > 0 else 0)
                    return ToolResult(False, (
                        f"Refused: removing {item.name} would bring the food to {_fmt(after)} PKR, below the "
                        f"{_fmt(self.minimum_order_pkr)} PKR minimum. To change how many you order, add the difference "
                        "instead (add_item). If the restaurant's count is wrong, do not change your order to match: tell them "
                        f"you want {want} x {item.name} in total and ask for the new total."
                    ))
                self.items.remove(item)
                return ToolResult(True, f"Removed {item.name}. " + self._total_text() + self._minimum_hint())
        in_cart = ", ".join(i.name for i in self.items) or "nothing yet"
        return ToolResult(False, f"Refused: '{name}' is not in the cart. The cart holds: {in_cart}.")

    def set_fees(self, delivery_fee_pkr: Decimal | None, tax_pkr: Decimal | None, corrected: bool = False) -> ToolResult:
        args = {"delivery_fee_pkr": delivery_fee_pkr, "tax_pkr": tax_pkr, "corrected": corrected}
        return self._record("set_fees", args, self._set_fees(delivery_fee_pkr, tax_pkr, corrected))

    def _set_fees(self, fee: Decimal | None, tax: Decimal | None, corrected: bool = False) -> ToolResult:
        if self.state != "open":
            return _closed(self.state, "fees")
        if fee is None and tax is None:
            return ToolResult(False, "Refused: Give the delivery fee, the tax, or both, as the restaurant stated them. Leave out one they have not said.")
        for value in (fee, tax):
            if value is None:
                continue
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                return ToolResult(False, "Refused: fees must be numbers of zero or more. Ask the restaurant to repeat the delivery fee and tax (use 0 if there is none).")
        partial = None  # the part the restaurant did not say, when it said the other (sweep 20261203-155634 late_delivery)
        if fee is not None and tax is not None:
            fee_refused, tax_refused = self._ungrounded(fee, "delivery fee"), self._ungrounded(tax, "tax")
            if fee_refused and not tax_refused:
                partial, fee = fee_refused, None
            elif tax_refused and not fee_refused:
                partial, tax = tax_refused, None
        for value, what in ((fee, "delivery fee"), (tax, "tax")):
            if value is not None and (refusal := self._ungrounded(value, what)):
                return refusal
        if not corrected:
            for label, old, new in (("delivery fee", self.delivery_fee_pkr, fee), ("tax", self.tax_pkr, tax)):
                if new is not None and old != 0 and new != old:
                    return ToolResult(False, f"Refused: The restaurant already said the {label} is {_fmt(old)} PKR. Do not change fees to make a total match. Ask the restaurant to read out the delivery fee and tax; if they clearly say a fee changed, call set_fees with corrected=true.")
        new_fee = self.delivery_fee_pkr if fee is None else fee
        new_tax = self.tax_pkr if tax is None else tax
        new_total = self._items_total() + new_fee + new_tax
        if new_total > self.brief.budget_pkr:
            return self._over_budget(f"a delivery fee of {_fmt(new_fee)} and tax of {_fmt(new_tax)}", new_total)
        self.delivery_fee_pkr, self.tax_pkr = new_fee, new_tax
        self._fee_known = self._fee_known or fee is not None
        self._tax_known = self._tax_known or tax is not None
        self._fees_set = self._fee_known and self._tax_known
        recorded = ", ".join(f"{label} {_fmt(value)} PKR" for label, value in (("delivery", fee), ("tax", tax)) if value is not None)
        missing = ""
        if not self._fee_known:
            missing = "The delivery fee is not recorded yet: ask the restaurant for it ('including delivery' is not a fee). "
        elif not self._tax_known:
            missing = "The tax is not recorded yet: ask the restaurant whether there is any. "
        if partial is not None:
            # Still a refusal, so the bot notices it, but the part the restaurant said is kept.
            return ToolResult(False, f"Recorded: {recorded} (the restaurant said it). Not recorded: {partial.message.removeprefix('Refused: ')}" + self._call_status())
        return ToolResult(True, f"Fees recorded: {recorded}. " + missing + self._total_text() + self._minimum_hint() + self._call_status())

    def set_minimum_order(self, minimum_pkr: Decimal) -> ToolResult:
        return self._record("set_minimum_order", {"minimum_pkr": minimum_pkr}, self._set_minimum_order(minimum_pkr))

    def _set_minimum_order(self, minimum: Decimal) -> ToolResult:
        if self.state != "open":
            return _closed(self.state, "the minimum order")
        if not isinstance(minimum, Decimal) or not minimum.is_finite() or minimum < 0:
            return ToolResult(False, "Refused: the minimum order must be a number of zero or more (0 = no minimum). Ask the restaurant to repeat the minimum.")
        if minimum == 0:  # spec 005: the restaurant said there is no minimum order
            if refusal := self._ungrounded(minimum, "minimum order"):
                return refusal
            if self.minimum_order_pkr is not None:
                return ToolResult(False, f"Refused: the restaurant already said the minimum order is {_fmt(self.minimum_order_pkr)} PKR. Do not drop it; if they clearly say there is no minimum after all, ask them to confirm.")
            self._minimum_known = True
            return ToolResult(True, "Recorded: no minimum order." + self._call_status())
        if refusal := self._ungrounded(minimum, "minimum order"):
            return refusal
        self.minimum_order_pkr = minimum
        self._minimum_known = True
        head = f"Minimum order recorded: {_fmt(minimum)} PKR of food (before delivery fee and tax)."
        if unpriced := [i.name for i in self.items if i.unit_price_pkr is None]:
            # Live test 2026-12-04: "Food subtotal is now 0 PKR" and no hint made the bot guess extra items.
            ask = ", and how much is ".join(f"one {name}" for name in unpriced)  # each on its own, not one sum (run 7)
            return ToolResult(True, (
                f"{head} The food subtotal is not known yet: {', '.join(unpriced)} has no price recorded. If the restaurant's "
                f"food total is below the minimum, do not suggest extra items yourself: ask the price of each item on its own, "
                f"'How much is {ask}?', record each price with set_price, and the tool will tell you what to add."
            ) + self._call_status())
        return ToolResult(True, f"{head} Food subtotal is now {_fmt(self._items_total())} PKR." + self._minimum_hint() + self._call_status())

    def missing_lines(self) -> list[str]:
        out = []
        for line in self.brief.wanted:
            have = self._filled(line.item)
            if not line.optional and have < line.quantity:
                out.append(f"{line.item}: need {line.quantity}, have {have}")
        return out

    def confirm_order(self, quoted_total_pkr: Decimal, delivery_minutes: int | None, restaurant_items: list[tuple[str, int]] | None = None) -> ToolResult:
        args = {"quoted_total_pkr": quoted_total_pkr, "delivery_minutes": delivery_minutes}
        if restaurant_items is not None:
            args["restaurant_items"] = restaurant_items
        return self._record("confirm_order", args, self._confirm_order(quoted_total_pkr, delivery_minutes, restaurant_items))

    def _readback_differences(self, restaurant_items: list[tuple[str, int]]) -> list[str]:
        """Differences between what the restaurant read back and the cart, as '<item>: restaurant n, order m'."""
        held: dict[frozenset[str], list] = {}
        for item in self.items:
            held.setdefault(normalise(item.name), [item.name, 0])[1] += item.quantity
        said: dict[frozenset[str], list] = {}  # cart line key (or the name's own words if unmatched) -> [display name, quantity]
        for name, quantity in restaurant_items:
            words = normalise(name)
            if words in held:
                key = words
            else:
                near = [k for k in held if words and (words <= k or k <= words)]
                key = near[0] if len(near) == 1 else words
            said.setdefault(key, [held[key][0] if key in held else name, 0])[1] += quantity
        out = []
        for key in [*held, *(k for k in said if k not in held)]:
            name = held[key][0] if key in held else said[key][0]
            heard, ordered = said.get(key, [name, 0])[1], held.get(key, [name, 0])[1]
            if heard != ordered:
                out.append(f"{name}: restaurant {heard}, order {ordered}")
        return out

    def _confirm_order(self, quoted: Decimal, minutes: int | None, restaurant_items: list[tuple[str, int]] | None = None) -> ToolResult:
        if self.state != "open":
            return _closed(self.state, "the order")
        if refusal := self._plan_first():
            return refusal
        if not isinstance(quoted, Decimal) or not quoted.is_finite() or quoted <= 0:
            return ToolResult(False, "Refused: the quoted total must be a number greater than zero. Ask the restaurant to repeat the total.")
        if not self._agreed_to_total_line(quoted) and (refusal := self._ungrounded(quoted, "total")):
            return refusal
        if minutes is None:  # the agent may leave it out: a required one was invented (20261206-191808, 20261218-154424)
            return ToolResult(False, "Refused: the restaurant has not said how long delivery takes. Ask them how long delivery will take, then confirm with what they say (the longest end of a range).")
        if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes < 1:
            return ToolResult(False, "Refused: delivery time must be a whole number of minutes, at least 1 (use the latest end of a range). Ask the restaurant how long it will take.")

        if self._listen and Decimal(minutes) not in self._minutes_said():
            # 75 of 76 successful real confirms used a time the restaurant said; the other was invented (20261130-123059).
            return ToolResult(False, f"Refused: the restaurant has not said {minutes} minutes. Ask them how long delivery will take, then confirm with what they say (the longest end of a range).")
        unknown = self._unknown_charges()
        if self._listen and unknown:  # spec 005 (a live-call rule, like spec 004): fee, tax and minimum known first
            what = ", ".join(unknown[:-1]) + (" and " if len(unknown) > 1 else "") + unknown[-1]
            return ToolResult(False, f"Refused: before confirming, you must know the {what}. Ask the restaurant about the {what} once, in one question, then record each (set_fees, set_minimum_order; use 0 only when they clearly say there is none)." + (" Ask about the delivery fee in its own question, for example: 'Is there a delivery fee, and how much is it?'" if "delivery fee" in unknown else ""))
        details = [(label, value) for label, value, given in (
            ("delivery address", self.brief.delivery_address, self._address_given),
            ("callback number", self.brief.callback_number, self._callback_given),
        ) if not given]
        if self._listen and details:  # spec 006: a delivery order needs the address and number
            what = " and ".join(label for label, _ in details)
            said = "; ".join(f"{label}: {value}" for label, value in details)
            return ToolResult(False, f"Refused: before confirming, give the restaurant your {what} ({said}). Say them now, then confirm again.")

        if restaurant_items is not None:
            differences = self._readback_differences(restaurant_items)
            if differences:
                return ToolResult(False, f"Refused: the restaurant's read-back does not match your order ({'; '.join(differences)}). Politely correct the restaurant with your order's items and quantities. Do not change the order to match; then confirm again with their read-back. If they will not correct it, end the call as not_ordered.")

        missing = self.missing_lines()
        if missing:
            return ToolResult(False, f"Refused: the order is incomplete: {'; '.join(missing)}. Add the missing items (or their listed substitutes); if they can't be had, end the call as not_ordered.")

        if self.minimum_order_pkr is not None and self._has_unpriced():
            return ToolResult(False, f"Refused: a {_fmt(self.minimum_order_pkr)} PKR minimum order applies to the food, but not every item has a price, so it cannot be checked. Ask the restaurant for each item's price to check the minimum order, record each with set_price, then confirm again.")

        excess = self._unneeded_excess()
        if excess:
            return ToolResult(False, f"Refused: the cart holds more than your brief wants ({excess}) and the minimum order doesn't need the extra. Use remove_item to drop the extra, then confirm.")

        total_only = not self.cart_total_known()
        total = self.cart_total()
        if total_only:
            # Nothing honest to sum: hold the restaurant's own total to the budget (and the deadline below),
            # and it cannot be lower than what is already recorded.
            if quoted < total:
                return ToolResult(False, f"Refused: The restaurant's total (Rs {_fmt(quoted)}) is less than the prices already recorded. Ask them to check the total.")
            unpriced = [i.name for i in self.items if i.unit_price_pkr is None]
            if unpriced and quoted == total:
                # FR-016: every item costs something, so a total equal to what is already recorded leaves the
                # unpriced items free: the restaurant's total does not include them.
                return ToolResult(False, f"Refused: Rs {_fmt(quoted)} is exactly what the other items and fees already add up to, so it does not include {', '.join(unpriced)}. Ask the restaurant whether {', '.join(unpriced)} is part of the order and for the total including it; if it is not available, remove it (remove_item).")
            floor = self._stated_floor()
            if quoted < floor and self._listen and (self._floor_asked_at is None or self._restaurant_lines == self._floor_asked_at):
                # Scored run 6 (20261203-174905) price_drop_optional: "1300 for one biryani" but "two are Rs 2450 with
                # delivery" (the right total); the bot gave up. Ask once which number is right before that.
                self._floor_asked_at = self._restaurant_lines
                stated = ", ".join(
                    f"{item.name} at {_fmt(locked[1])} each"
                    for item in self.items
                    if item.unit_price_pkr is None and (locked := self._price_lock.get(normalise(item.name)))
                )
                return ToolResult(False, (
                    f"Refused: the restaurant said {stated}, which does not fit its total of Rs {_fmt(quoted)}. Ask them "
                    "which is right: the price of one, or the total. Do not state a total yourself. If they correct the price, "
                    "record it with set_price and price_corrected=true, then confirm again."
                ))
            if quoted < floor:
                return ToolResult(False, f"Refused: Rs {_fmt(quoted)} is less than the prices the restaurant already stated ({_fmt(floor)} PKR with the recorded fees). Never confirm a total the restaurant did not say. If they will not lower the price, end the call as not_ordered.")
            if quoted > self.brief.budget_pkr:
                optional = {line.item for line in self.brief.wanted if line.optional}
                if self.brief.menu_mode and not any(i.line_item in optional for i in self.items):
                    return ToolResult(False, "Refused: " + self._replan_text(quoted))
                return ToolResult(False, f"Refused: the restaurant's total of {_fmt(quoted)} PKR is over your budget of {_fmt(self.brief.budget_pkr)} PKR." + self._total_only_way_out())
        elif quoted != total:
            if self._listen and self._mismatch_at is not None and self._restaurant_lines > self._mismatch_at:
                # The restaurant has spoken since the first mismatch (asked to itemise) and the total still does not match.
                return ToolResult(False, f"Refused: the restaurant's total still does not match the prices and fees it gave, even after you asked it to check. Do not argue and do not work out a total yourself; {END_MISMATCH}.")
            # The code's total and sum, said once; if the restaurant answers with another wrong total: the goodbye above.
            if self._mismatch_at is None:
                self._mismatch_at = self._restaurant_lines
            return ToolResult(False, self._total_line(quoted))

        if self._below_minimum():
            return ToolResult(False, self._minimum_refusal())

        start = self.brief.call_time or self.now
        eta = start + timedelta(minutes=minutes)
        deadline = self.brief.deadline(start)  # menu mode: an earlier clock time is the next day
        if eta > deadline:
            return ToolResult(False, f"Refused: delivery in {minutes} minutes means {eta:%H:%M}, after the {self.brief.deliver_by:%H:%M} deadline. Ask whether it can be faster; if not, end the call as not_ordered.")

        self.state = "confirmed"
        self.quoted_total_pkr = quoted
        self.confirmed_at_total_only = total_only
        self.delivery_eta = eta
        return ToolResult(True, f'Order confirmed at {_fmt(quoted)} PKR, delivery by about {eta:%H:%M}. Now say exactly "{ORDER_GOODBYE}" to the restaurant, once, then call end_call with outcome "ordered".')

    def _unneeded_excess(self) -> str:
        """Describe over-filled lines if the minimum doesn't need the extra, else ''."""
        parts, excess_value = [], Decimal(0)
        for line in self.brief.wanted:
            over = self._filled(line.item) - line.quantity
            if over <= 0:
                continue
            parts.append(f"{line.item}: wanted {line.quantity}, have {line.quantity + over}")
            prices = sorted((i.unit_price_pkr for i in self.items if i.line_item == line.item and i.unit_price_pkr is not None for _ in range(i.quantity)), reverse=True)
            excess_value += sum(prices[:over], Decimal(0))
        if not parts:
            return ""
        minimum = self.minimum_order_pkr
        if minimum is not None and self._items_total() - excess_value < minimum:
            return ""
        return "; ".join(parts)

    def _menu_minimum_text(self) -> str:
        """Menu mode's way out when nothing in the cart or the plan reaches the minimum within budget: a new plan with
        other offered dishes may (reviewer probe: 1 boti 720 was told to give up; 1 boti + 2 raita = 1020 fits)."""
        food = self._items_total()
        return (f"The food is Rs {_say(food)}, Rs {_say(self.minimum_order_pkr - food)} short of the Rs "
                f"{_say(self.minimum_order_pkr)} minimum. Call plan_order again with other or more items the restaurant "
                "offered that reach the minimum within your budget; only if nothing they offered does, end the call as "
                "not_ordered.")

    def _minimum_refusal(self) -> str:
        if self.brief.menu_mode:
            text = self._menu_minimum_text()
            hint = self._minimum_hint()  # a cart item that covers it within budget is still the simplest way
            return "Refused: " + text + ("" if hint.strip() == text else hint)
        shortfall = self.minimum_order_pkr - self._items_total()
        optional = [l.item for l in self.brief.wanted if l.optional]
        wanted = [l.item for l in self.brief.wanted if not l.optional]
        options = []
        if optional:
            options.append(f"optional items ({', '.join(optional)})")
        options.append(f"extra quantity of wanted items ({', '.join(wanted)})")
        return (
            f"Refused: the food subtotal is {_fmt(self._items_total())} PKR, {_fmt(shortfall)} PKR short of the restaurant's "
            f"{_fmt(self.minimum_order_pkr)} PKR minimum (delivery fee and tax don't count). You may add {' or '.join(options)} "
            "to reach it, staying within budget; otherwise end the call as not_ordered." + self._minimum_hint()
        )

    def end(self, outcome: Literal["ordered", "not_ordered"], reason: str) -> ToolResult:
        return self._record("end", {"outcome": outcome, "reason": reason}, self._end(outcome, reason))

    def _end(self, outcome: str, reason: str) -> ToolResult:
        if self.state == "ended":
            return ToolResult(False, "Refused: the call has already ended; nothing more to do.")
        if outcome not in ("ordered", "not_ordered"):
            return ToolResult(False, "Refused: outcome must be 'ordered' or 'not_ordered'.")
        if outcome == "ordered" and self.state != "confirmed":
            return ToolResult(False, "Refused: you can only end as 'ordered' after confirm_order succeeds. Confirm the order with the restaurant first, or end as not_ordered if you can't.")
        if outcome == "ordered" and self._listen and not self._spoke_after_confirm and not self._silent_end_refused:
            self._silent_end_refused = True  # spec 009 FR-003: once only, so an order never becomes a dropped call
            return ToolResult(False, f'Refused: you have not answered the restaurant since the order was confirmed. Say exactly "{ORDER_GOODBYE}" first, then call end_call again.')
        if outcome == "not_ordered" and self.state == "confirmed":
            return ToolResult(False, "Refused: the order is already confirmed, so it can't end as not_ordered. End with outcome 'ordered'.")
        if outcome == "not_ordered" and self._gives_up_without_replan():
            self._replan_refused = True
            return ToolResult(False, REPLAN_BEFORE_GIVING_UP)
        if outcome == "not_ordered" and (refusal := self._ask_options_first()):
            return refusal
        if outcome == "not_ordered" and self._gives_up_too_early():
            self._give_up_refused = True
            return ToolResult(False, (
                "Refused: your order is complete, every price and fee is recorded, it fits your budget and any minimum order, "
                "and you have not tried to confirm it. Do not give up yet and do not state a total yourself: read your order back "
                f"({self._order_text()}), ask the restaurant for the total and the delivery time, then call confirm_order with what "
                "they say. If the restaurant cannot deliver in time or truly cannot take the order, tell them politely and call end_call again."
            ))
        self.state = "ended"
        return ToolResult(True, f"Call ended as {outcome}: {reason}")
