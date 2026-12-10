"""Item-name matching (tolerant of case, word order and plurals, never of partial names) and "sold out" phrasing."""

import re

from order_agent.model.brief import OrderBrief, WantedLine


def _singular(word: str) -> str:
    """One key for singular and plural: drop a trailing "s" (not "ss"), then a trailing "e", so cookie/cookies,
    shake/shakes and dish/dishes each collapse (final review: "-es" used to give "cooki" vs "cookie")."""
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]
    return word


def normalise(name: str) -> frozenset[str]:
    words = re.sub(r"[^a-z]", " ", name.lower()).split()
    return frozenset(_singular(w) for w in words)


def match_line(brief: OrderBrief, name: str) -> tuple[WantedLine, bool] | None:
    """Return (line, is_substitute) for the brief line this name fills, else None."""
    target = normalise(name)
    if not target:
        return None
    for line in brief.wanted:
        if normalise(line.item) == target:
            return line, False
        if any(normalise(sub) == target for sub in line.substitutes):
            return line, True
    return None


# The restaurant saying an item is unavailable (live check 20261202-150619: the bot removed its required, available
# biryani to match the restaurant's mistaken version of the order). Lives here, not in rules.py, so planning.py can
# use it without importing the rules engine (which imports planning.py).
_UNAVAILABLE = re.compile(
    r"\b(?:sold\s+out|not\s+available|unavailable|(?:don'?t|do\s+not|doesn'?t|does\s+not)\s+have|out\s+of|finished|"
    r"no\s+more|(?:is|are)n'?t\s+available|ran\s+out|run\s+out)\b",
    re.I,
)


def mentions_unavailable(text: str) -> bool:
    """Whether a line says something is sold out or not available ("biryani is finished today")."""
    return bool(_UNAVAILABLE.search(text))


# Where one statement about availability ends and the next (often an offer) begins; a comma does not split, so
# "we don't have biryani or karahi" keeps both items unavailable.
_CLAUSE_SPLIT = re.compile(r"[.?!;]+|\b(?:but|however|although|though|only|instead)\b|\bwe\s+(?:have|['’]?ve\s+got|can\s+(?:give|offer|do|make))\b", re.I)


def clauses(text: str) -> list[str]:
    """A line split where one statement ends and the next begins ("biryani is finished. We have karahi")."""
    return _CLAUSE_SPLIT.split(text)
