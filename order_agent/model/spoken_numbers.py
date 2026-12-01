"""Every amount a line of speech could mean (spec 004). Domain-free: it knows nothing about restaurants.

It reads digits ("Rs 2,700/-", "2.7k", "2.5 lakh") and English number words ("two thousand seven hundred
and fifty", "twenty-five lakh"), including spoken prices ("twenty-seven fifty" = 2750, "one fifty" = 150).
It is generous on purpose: when a phrase can be read more than one way, every reading is returned. An extra
reading only makes a grounding check more lenient; a missed one would refuse a number that was said.
Urdu or Roman Urdu words can be added later by extending the word tables.
"""

import re
from decimal import Decimal

_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_LARGE = {
    "thousand": 1000, "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000,
    "million": 1_000_000, "crore": 10_000_000, "crores": 10_000_000,
}
_MULTIPLIERS = {"k": 1000, "hundred": 100, **_LARGE}

_DIGITS = re.compile(
    r"(?<!\d)(?<!\d\.)(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?"  # 2,700 / 2700 / 2.7
    r"(?:\s*(" + "|".join(sorted(_MULTIPLIERS, key=len, reverse=True)) + r")\b)?",
    re.IGNORECASE,
)
_WORD = re.compile(r"[a-z]+|[,.;!?]")  # a full stop ends a number said in words; a comma does not (see _from_words)


def _clean(value: Decimal) -> Decimal:
    return value.quantize(Decimal(1)) if value == value.to_integral_value() else value.normalize()


def _from_digits(text: str) -> set[Decimal]:
    found = set()
    for whole, frac, mult in _DIGITS.findall(text):
        value = Decimal(whole.replace(",", "") + (f".{frac}" if frac else ""))
        if mult:
            value *= _MULTIPLIERS[mult.lower()]
        found.add(_clean(value))
    return found


def _standard(run: list[str]) -> int:
    """'two thousand seven hundred and fifty' -> 2750; 'twenty five lakh' -> 2500000."""
    total = current = 0
    for word in run:
        if word in _UNITS:
            current += _UNITS[word]
        elif word in _TENS:
            current += _TENS[word]
        elif word == "hundred":
            current = (current or 1) * 100
        elif word in _LARGE:
            total += (current or 1) * _LARGE[word]
            current = 0
    return total + current


def _groups(run: list[str]) -> list[int] | None:
    """Split a run without scale words into numbers below 100 ('twenty seven fifty' -> [27, 50])."""
    groups: list[int] = []
    open_ten = False  # the last group is a bare ten that a unit may still join ("twenty" + "seven")
    for word in run:
        if word in _TENS:
            groups.append(_TENS[word])
            open_ten = True
        elif word in _UNITS:
            if open_ten and 1 <= _UNITS[word] <= 9:
                groups[-1] += _UNITS[word]
            else:
                groups.append(_UNITS[word])
            open_ten = False
        else:
            return None  # hundred, thousand, ...: not a spoken price
    return groups


def _from_words(text: str) -> set[Decimal]:
    found: set[Decimal] = set()
    runs: list[list[str]] = []
    run: list[str] = []
    for token in _WORD.findall(text.lower().replace("-", " ")):
        if token in _UNITS or token in _TENS or token == "hundred" or token in _LARGE:
            run.append(token)
        elif token == "oh" and run:
            run.append(token)  # "eleven oh five" = 1105; a leading "Oh, ..." is not part of a number
        elif token == "and" and run:
            continue  # "two thousand seven hundred and fifty" stays one run
        elif token == "," and run:
            run.append(",")  # "two thousand, seven hundred" stays one run, but each part is read too (below)
        elif run:  # any other word, or a full stop: "two thousand one hundred. Forty-five" is two numbers
            runs.append(run)
            run = []
    if run:
        runs.append(run)
    for run in runs:
        while run and run[-1] == ",":
            run.pop()
        if "," in run:
            # "nine hundred, one chicken karahi ...": the joined reading (901) may be wrong, so each part counts too
            part: list[str] = []
            for word in [*run, ","]:
                if word == "," and part:
                    found.add(Decimal(_standard([w for w in part if w != "oh"])))
                    part = []
                elif word != ",":
                    part.append(word)
            run = [w for w in run if w != ","]
        if not run:
            continue
        if "oh" in run:
            at = run.index("oh")
            hi, lo = _groups(run[:at]), _groups(run[at + 1:])
            if hi and lo and len(hi) == 1 and len(lo) == 1 and 1 <= lo[0] <= 9:
                found.add(Decimal(hi[0] * 100 + lo[0]))  # "eleven oh five" = 1105
            run = [w for w in run if w != "oh"]
            if not run:
                continue
        found.add(Decimal(_standard(run)))
        groups = _groups(run)
        if groups:
            found.update(Decimal(g) for g in groups)
            if len(groups) == 2 and groups[0] >= 1 and groups[1] >= 10:
                found.add(Decimal(groups[0] * 100 + groups[1]))  # "twenty seven fifty" = 2750
    return found


def amounts_in(text: str) -> set[Decimal]:
    """Every amount the text could mean, as Decimals."""
    return _from_digits(text) | _from_words(text)
