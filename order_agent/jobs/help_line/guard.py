"""The help line's spoken-price guard (spec 011 Decision 4): the job's ``spoken_text`` hook.

A sentence the agent is about to say is kept only if every amount in it is one the restaurant file holds (its prices,
delivery fee, tax, minimum order and delivery minutes: model/menu_lookup.file_amounts) or a small count (up to ten:
"two naans"). Otherwise it is dropped: not spoken, not shown, not kept in the LLM's context (the session's speech
filter, contracts/job-interface.md guarantee 5), and logged and recorded for the report. So an invented price, or a
total the LLM added up itself, never reaches the caller.

Each number in the sentence is read on its own (digits, or a run of number words, "seven hundred and ninety", "seven
ninety") with model/spoken_numbers.amounts_in, and passes when any of its readings is allowed.
"""

import re
from collections.abc import Iterable
from decimal import Decimal

from loguru import logger

from order_agent.model.spoken_numbers import amounts_in

MAX_COUNT = Decimal(10)  # a number up to this is a count ("two naans"), never a price on this menu

_UNITS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
          "seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_SCALES = ("hundred", "thousand", "lakh", "lakhs", "lac", "lacs", "million", "crore", "crores")
_NUMBER_WORDS = frozenset((*_UNITS, *_TENS, *_SCALES))
_DIGIT_SUFFIX = frozenset(("k", *_SCALES))  # "2.5 lakh", "2.7k"
_TOKEN = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|[a-z]+|[^\sa-z\d]", re.I)


def _numbers(sentence: str) -> list[str]:
    """Each number in the sentence as its own text: a digit amount (with a "k"/"lakh" after it), or a run of number
    words joined by "-", "oh", or an "and" after a scale word ("seven hundred and ninety", not "six and seven")."""
    tokens = [t.group(0) for t in _TOKEN.finditer(sentence)]
    found: list[str] = []
    i = 0
    while i < len(tokens):
        token, low = tokens[i], tokens[i].lower()
        if token[0].isdigit():
            if i + 1 < len(tokens) and tokens[i + 1].lower() in _DIGIT_SUFFIX:
                found.append(f"{token} {tokens[i + 1]}")
                i += 2
            else:
                found.append(token)
                i += 1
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
        found.append(" ".join(run))
    return found


class PriceGuard:
    def __init__(self, allowed: Iterable[Decimal]) -> None:
        self.allowed = frozenset(Decimal(a) for a in allowed)
        self.blocked: list[str] = []

    def _known(self, number: str) -> bool:
        readings = amounts_in(number)
        return not readings or max(readings) <= MAX_COUNT or bool(readings & self.allowed)

    def __call__(self, sentence: str) -> str:
        unknown = [n for n in _numbers(sentence) if not self._known(n)]
        if not unknown:
            return sentence
        logger.warning(f"Help line: dropped a sentence with an amount not in the restaurant file "
                       f"({', '.join(unknown)}): {sentence!r}")
        self.blocked.append(sentence)
        return ""
