"""Menu mode: which dishes are on the menu as heard, so the agent never plans a dish from its own general knowledge.

A dish is on the menu as heard when a restaurant line named it, or when the agent asked about it by name and the
restaurant's next line affirmed it ("Do you have chicken karahi?" / "Yes, nine hundred"). Restaurant lines are
speech-to-text, so punctuation may be missing and prices are often in words; prices and other numbers also mark
where one dish name ends.

Must not import rules.py: the rules engine imports this module.
"""

import re
from dataclasses import dataclass

from order_agent.model.matching import mentions_unavailable, normalise
from order_agent.model.spoken_numbers import amounts_in

# Letters make a word; digits and these punctuation marks end a said name. Apostrophes and hyphens do not
# ("chef's special", "chicken-tikka").
_TOKEN = re.compile(r"[a-z]+|\d+|[,.;:!?()/&|–—]", re.I)
# Words that cannot be part of a dish name, so they end one (or come before one): joiners, price and size words,
# fillers and small talk (English and Roman Urdu). Number words ("nine hundred") are found by amounts_in instead.
_NOT_IN_A_NAME = frozenset({
    "and", "or", "aur", "ya", "is", "are", "was", "for", "at", "only", "sirf", "each", "per", "rupee", "rupees", "rs",
    "rupay", "rupaye", "price", "prices", "cost", "costs", "will", "would", "also", "too", "available", "please",
    "sir", "madam", "ji", "hai", "hain", "ka", "ki", "ke", "bhi", "wala", "wali", "the", "a", "an", "we", "ve", "it",
    "that", "this", "there", "our", "you", "can", "have", "got", "get", "give", "offer", "serve", "do", "like", "in",
    "full", "half", "quarter", "large", "medium", "small", "regular", "yes", "no", "okay", "ok", "then", "but", "so",
    "well", "um", "uh", "er", "ah", "hmm", "acha", "achha", "plus", "today", "now", "right",
})
# A said name longer than this is several dishes run together without punctuation or prices ("chicken tikka boti
# seekh kabab naan raita"), so a name inside it is not refused as shortened.
_LONGEST_DISH = 5
_LEAD = r"^\W*(?:(?:um+|uh+|er+|ah+|hmm+|okay|ok|well|so|acha|achha)\b\W*)*"  # filler before the answer
_DENIAL = re.compile(_LEAD + r"(?:no|nope|nahin?|ji\s+nahin?|sorry)\b", re.I)
_YES = re.compile(_LEAD + r"(?:yes|yeah|ji|haan|han|sure|we\s+do|available)\b", re.I)


@dataclass(frozen=True)
class _Word:
    text: str  # lowercase
    start: int  # span in the line it came from
    end: int
    cut_before: bool  # punctuation or digits between this word and the one before


def _words(line: str) -> list[_Word]:
    words, cut = [], False
    for m in _TOKEN.finditer(line):
        if m.group(0)[0].isalpha():
            words.append(_Word(m.group(0).lower(), m.start(), m.end(), cut))
            cut = False
        else:
            cut = True
    return words


def _runs(words: list[_Word], target: frozenset[str]):
    """(start, stop) of every contiguous run of words that normalises to the target name."""
    for i in range(len(words)):
        for j in range(i + 1, len(words) + 1):
            seen = normalise(" ".join(w.text for w in words[i:j]))
            if not seen <= target:
                break
            if seen == target:
                yield i, j


def _not_in_a_name(word: _Word) -> bool:
    return word.text in _NOT_IN_A_NAME or bool(amounts_in(word.text))


def _said_name(words: list[_Word], start: int, stop: int) -> tuple[int, int]:
    """The whole name the restaurant said around the run words[start:stop]: more words of the same name may come
    before ("chicken" + "tikka boti") or after ("chicken tikka" + "boti"), up to punctuation, a digit or a word
    that cannot be part of a name."""
    while start > 0 and not words[start].cut_before and not _not_in_a_name(words[start - 1]):
        start -= 1
    while stop < len(words) and not words[stop].cut_before and not _not_in_a_name(words[stop]):
        stop += 1
    return start, stop


def _affirms(line: str) -> bool:
    """Whether a restaurant line answers "Do you have X?" with yes: it starts with yes / ji / haan / sure / we do /
    available, or gives a price (a "one minute" is not one), and does not say no or sold out."""
    if _DENIAL.match(line) or mentions_unavailable(line):
        return False
    return bool(_YES.match(line)) or any(a >= 10 for a in amounts_in(line))


class HeardMenu:
    """Fed every line of the call in order; says whether a dish name is on the menu as heard."""

    def __init__(self) -> None:
        self._restaurant: list[tuple[str, list[_Word]]] = []
        self._asked: list[str] = []  # agent lines since the last restaurant line
        self._affirmed: list[list[_Word]] = []  # agent lines the next restaurant line answered with yes

    def restaurant_said(self, text: str) -> None:
        if not text.strip():
            return
        if _affirms(text):
            self._affirmed.extend(_words(asked) for asked in self._asked)
        self._asked = []
        self._restaurant.append((text, _words(text)))

    def agent_said(self, text: str) -> None:
        self._asked.append(text)

    def check(self, name: str) -> str | None:
        """None if the dish is on the menu as heard; otherwise why not, to put in the tool refusal."""
        target = normalise(name)
        if target:
            shortened = None
            for line, words in self._restaurant:
                for start, stop in _runs(words, target):
                    first, last = _said_name(words, start, stop)
                    if (first, last) == (start, stop) or last - first > _LONGEST_DISH:
                        return None
                    shortened = shortened or line[words[first].start:words[last - 1].end]
            if shortened:
                return f"Use the name as the restaurant said it: '{shortened}'."
            if any(next(_runs(words, target), None) for words in self._affirmed):
                return None
        return f"'{name}' has not been offered by the restaurant. Ask what they have first."
