"""The help line's spoken-price guard (spec 011 Decision 4): the job's ``spoken_text`` hook.

A sentence the agent is about to say is kept only if every number in it is grounded in the restaurant file: a money
amount the file holds (its prices, delivery fee, tax, minimum order: model/menu_lookup.price_amounts), the delivery
minutes in a sentence about minutes, or a small count (up to ten: "two naans") that is not next to "Rs", "PKR" or
"rupees". Otherwise the sentence is dropped: not spoken, not shown, not kept in the LLM's context (the session's speech
filter, contracts/job-interface.md guarantee 5), and logged and recorded for the report. So an invented price, or a
total the LLM added up itself, never reaches the caller.

Each number is read on its own and judged by its full reading, the largest that model/spoken_numbers.amounts_in gives
for it ("2 thousand" is 2000, not the 1000 of "thousand"; "seven ninety" is 790). A run of two or more single digits,
said or written ("nine zero zero", "9 0 0"), is one digit string (900). "half a thousand" is 500.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from loguru import logger

from order_agent.model.menu_lookup import price_amounts
from order_agent.model.restaurant import Restaurant
from order_agent.model.spoken_numbers import amounts_in

MAX_COUNT = Decimal(10)  # a number up to this is a count ("two naans"), never a price on this menu

_DIGIT_WORDS = {w: str(i) for i, w in enumerate("zero one two three four five six seven eight nine".split())}
_UNITS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
          "seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_SCALES = ("hundred", "thousand", "lakh", "lakhs", "lac", "lacs", "million", "crore", "crores")
_NUMBER_WORDS = frozenset((*_UNITS, *_TENS, *_SCALES))
_DIGIT_SUFFIX = frozenset(("k", *_SCALES))  # "2.5 lakh", "2.7k"
_CURRENCY = frozenset(("rs", "pkr", "rupee", "rupees"))
_MINUTES = re.compile(r"\bmin(?:ute)?s?\b", re.I)
_TOKEN = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|[a-z]+|[^\sa-z\d]", re.I)


@dataclass(frozen=True)
class _Number:
    text: str  # what amounts_in reads
    value: Decimal | None  # set when the reading is fixed here (a digit string, "half a ...")
    start: int  # token span, to see the words around it
    end: int


def _is_single_digit(token: str) -> bool:
    return (len(token) == 1 and token.isdigit()) or token.lower() in _DIGIT_WORDS


def _digit(token: str) -> str:
    return token if token.isdigit() else _DIGIT_WORDS[token.lower()]


def _numbers(tokens: list[str]) -> list[_Number]:
    """Each number in the tokens: a digit string of single digits, a digit amount (with a "k"/"lakh" after it, also
    "9-hundred"), or a run of number words joined by "-", "oh", or an "and" after a scale word."""
    found: list[_Number] = []
    i = 0
    while i < len(tokens):
        token, low = tokens[i], tokens[i].lower()
        start = i
        if _is_single_digit(token) and i + 1 < len(tokens) and _is_single_digit(tokens[i + 1]):
            digits = []
            while i < len(tokens) and _is_single_digit(tokens[i]):
                digits.append(_digit(tokens[i]))
                i += 1
            found.append(_Number(" ".join(tokens[start:i]), Decimal("".join(digits)), start, i))
            continue
        if token[0].isdigit():
            i += 1
            if i + 1 < len(tokens) and tokens[i] == "-" and tokens[i + 1].lower() in _DIGIT_SUFFIX:
                i += 1  # "9-hundred"
            if i < len(tokens) and tokens[i].lower() in _DIGIT_SUFFIX:
                found.append(_Number(f"{token} {tokens[i]}", None, start, i + 1))
                i += 1
            else:
                found.append(_Number(token, None, start, start + 1))
            continue
        if low not in _NUMBER_WORDS:
            i += 1
            continue
        run = [low]
        i += 1
        while i < len(tokens):
            low = tokens[i].lower()
            nxt = tokens[i + 1].lower() if i + 1 < len(tokens) else ""
            if low in _NUMBER_WORDS:
                run.append(low)
                i += 1
            elif low in ("-", "oh") and nxt in _NUMBER_WORDS:
                i += 1  # "forty-five", "eleven oh five"
                if low == "oh":
                    run.append("oh")
            elif low == "and" and run[-1] in _SCALES and nxt in _NUMBER_WORDS:
                run.append("and")
                i += 1
            else:
                break
        text = " ".join(run)
        half = start >= 2 and tokens[start - 1].lower() == "a" and tokens[start - 2].lower() == "half"
        value = max(amounts_in(text)) / 2 if half and amounts_in(text) else None  # "half a thousand" = 500
        found.append(_Number(text, value, start - 2 if half else start, i))
    return found


class PriceGuard:
    def __init__(self, prices: Iterable[Decimal], minutes: Iterable[Decimal] = ()) -> None:
        self.prices = frozenset(Decimal(a) for a in prices)
        self.minutes = frozenset(Decimal(m) for m in minutes)
        self.blocked: list[str] = []

    @classmethod
    def for_restaurant(cls, restaurant: Restaurant) -> "PriceGuard":
        return cls(price_amounts(restaurant), minutes=(Decimal(restaurant.delivery_minutes),))

    def _known(self, number: _Number, tokens: list[str], about_minutes: bool) -> bool:
        if number.value is not None:
            value = number.value
        else:
            readings = amounts_in(number.text)
            if not readings:
                return True
            value = max(readings)  # the full reading
        if value in self.prices or (about_minutes and value in self.minutes):
            return True
        if value > MAX_COUNT:
            return False
        near = [t.lower() for t in tokens[max(0, number.start - 2):number.start] + tokens[number.end:number.end + 1]]
        return not any(t in _CURRENCY for t in near)  # "Rs 5" is a price, "two naans" a count

    def unknown_amounts(self, sentence: str) -> list[str]:
        """The numbers in the sentence that the file does not ground (none: the sentence may be said)."""
        tokens = [t.group(0) for t in _TOKEN.finditer(sentence)]
        about_minutes = bool(_MINUTES.search(sentence))
        return [n.text for n in _numbers(tokens) if not self._known(n, tokens, about_minutes)]

    def __call__(self, sentence: str) -> str:
        unknown = self.unknown_amounts(sentence)
        if not unknown:
            return sentence
        logger.warning(f"Help line: dropped a sentence with an amount not in the restaurant file "
                       f"({', '.join(unknown)}): {sentence!r}")
        self.blocked.append(sentence)
        return ""
