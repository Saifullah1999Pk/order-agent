"""Menu mode: which dishes are on the menu as heard, so the agent never plans a dish from its own general knowledge.

A dish is on the menu as heard when a restaurant line offered it, or when the agent asked about it by name and the
restaurant's next answer affirmed it ("Do you have chicken karahi?" / "Yes, nine hundred"). A clause that says a dish
is sold out or not there ("we don't have mutton karahi", "sorry, karahi is finished") does not offer it, and a later
one withdraws it. Restaurant lines are speech-to-text, so punctuation may be missing and prices are often in words.

Lines are cut into clauses (sentence ends, commas, "but", "only", ...) and clauses into items (at "and"/"or" and at
prices), dropping lead-ins ("we have", "there's") and anything from a linking word on ("is nine hundred",
"comes with naan"). A planned name that is part of a longer item the restaurant said ("chicken tikka" for
"chicken tikka boti") is refused, so later read-back matching stays exact.

Must not import rules.py: the rules engine imports this module.
"""

import re
from dataclasses import dataclass

from order_agent.model.matching import clauses, mentions_unavailable, normalise
from order_agent.model.spoken_numbers import amounts_in

# A word, with any contraction ending dropped ("there's" -> "there", "karahi's" -> "karahi"); digits, & and / split
# items.
_TOKEN = re.compile(r"([a-z]+)(?:['’][a-z]+)?|\d[\d,.]*|[&/]", re.I)
_JOINERS = frozenset({"and", "or", "aur", "ya", "mein"})  # "mein": Roman Urdu "in" ("BBQ mein tikka boti")
# Words that come before a dish name and are not part of it ("we have", "there's", "do you have", "what about").
_LEAD_INS = frozenset({
    "we", "i", "you", "they", "there", "here", "it", "is", "are", "have", "has", "got", "make", "makes", "serve",
    "serves", "offer", "offers", "do", "does", "can", "could", "would", "will", "give", "get", "also", "today", "um",
    "uh", "er", "ah", "hmm", "okay", "ok", "so", "well", "yes", "yeah", "ji", "haan", "han", "sure", "sir", "the", "a",
    "an", "any", "some", "our", "what", "about", "how", "much", "in", "like", "want", "need", "please", "acha",
    "achha", "sirf", "just", "then", "plus", "available", "actually", "hamare", "humare", "hamaray", "paas", "pas",
    "aap", "ap",
})
# Words that end a dish name: what follows is about the dish, not part of it ("is nine hundred", "comes with naan",
# "milegi", "full"). Only after the first word, so "half chicken karahi" keeps "half".
_LINKS = frozenset({
    "is", "are", "was", "were", "which", "that", "who", "comes", "come", "costs", "cost", "for", "at", "milegi",
    "milega", "milenge", "milta", "milti", "hai", "hain", "ka", "ki", "ke", "will", "would", "only", "also", "too",
    "please", "sir", "available", "each", "per", "rupee", "rupees", "rs", "full", "half", "quarter", "today", "now",
    "the", "it", "we", "you", "bhi", "wala", "wali", "ji", "then", "right", "plus", "here", "there", "sorry", "no",
    "yes", "nahi", "nahin",
})
# A longer item than this is several dishes run together without punctuation or prices ("chicken tikka boti seekh
# kabab naan raita"), so it is not evidence that a name inside it was shortened.
_LONGEST_DISH = 5
_FILLER = r"^\W*(?:(?:um+|uh+|er+|ah+|hmm+|okay|ok|well|so|acha|achha)\b\W*)*"
# A sentence that opens with a denial offers nothing until an offering pivot ("only", "but", "we have", "there is",
# "sirf": see _scopes); "No problem" and "Sorry, can you repeat that?" deny too, but only an unavailability statement
# withdraws a dish.
_DENIAL_START = re.compile(
    _FILLER + r"(?:no|not|nope|sorry|nahin?|ji\s+nahin?|(?:we\s+)?(?:don['’]?t|do\s+not)\s+have)\b", re.I
)
_NAHI = re.compile(r"\bnahin?\b", re.I)
# Said unavailable, beyond matching.mentions_unavailable (kept local so rules.py's callers do not change).
_UNAVAILABLE_TOO = re.compile(
    r"\b(?:not\s+there|(?:don['’]?t|do\s+not)\s+make|nahin?\s+(?:milegi|milega|hai)|khatam)\b", re.I
)
_PIVOT = re.compile(r"\b(?:there\s+is|there['’]s|sirf)\b", re.I)  # more offering pivots than matching.clauses has
_YES = re.compile(_FILLER + r"(?:yes|yeah|ji|haan|han|sure|we\s+do|available)\b", re.I)
_HOLD = re.compile(  # only at the start of the reply: "Wait time is long but yes" is an answer
    _FILLER + r"(?:(?:yes|yeah|ji|haan|han|sure|sir)\b\W*)*"
    r"(?:(?:one|1|a|ek)\s+(?:second|sec|minute|min|moment)|let\s+me\s+(?:check|see)|hold\s+on|wait\b(?!\s+time)|ruko)\b",
    re.I,
)
# The agent asked about a dish or asked for it, so a bare "Sorry, it's finished" answers it.
_ASKING = re.compile(
    r"\?|^\W*(?:and\s+)?(?:do\s+you|is\s+there|have\s+you|any|what\s+about)\b|\bplease\b"
    r"|\b(?:i['’]?d\s+like|i\s+want|can\s+i\s+(?:get|have)|give\s+me)\b",
    re.I,
)
# Words of a reply that name no dish ("Sorry, it's finished"), besides lead-ins and linking words.
_NO_DISH = frozenset({
    "sorry", "no", "not", "nope", "nahi", "nahin", "hai", "khatam", "finished", "sold", "out", "of", "unavailable",
    "more", "ran", "run", "make", "don", "doesn", "isn", "aren", "abhi", "already", "over", "anything", "else",
})
_TIME_UNIT = re.compile(r"^(?:minutes?|mins?|seconds?|secs?|hours?|hrs?)\W*$", re.I)
_NUMBER_GLUE = frozenset({"and", "a", "an", "half", "to", "or"})  # "an hour and a half", "thirty to forty minutes"


@dataclass(frozen=True)
class _Word:
    text: str  # lowercase, contraction ending dropped
    start: int  # span in the clause it came from
    end: int
    cut_before: bool  # a digit, & or / between this word and the one before


@dataclass(frozen=True)
class _Clause:
    at: int  # when it was said: clauses are counted through the call
    text: str
    words: list[_Word]
    denied: bool  # offers nothing: in a sentence that denies ("Sorry, ...", "We don't have ...")
    unavailable: bool  # in a sentence that says something is sold out or not there
    items: list[tuple[int, int]]  # (start, stop) in words of each item it names


def _words(text: str) -> list[_Word]:
    words, cut = [], False
    for m in _TOKEN.finditer(text):
        if m.group(1):
            words.append(_Word(m.group(1).lower(), m.start(), m.end(1), cut))
            cut = False
        else:
            cut = True
    return words


def _norm(words: list[_Word]) -> frozenset[str]:
    return normalise(" ".join(w.text for w in words))


def _items(words: list[_Word]) -> list[tuple[int, int]]:
    """(start, stop) of each item named in a clause: pieces between joiners and numbers, without lead-ins and with
    nothing from a linking word on."""
    found, first = [], 0
    for k in range(len(words) + 1):
        skip = k < len(words) and (words[k].text in _JOINERS or bool(amounts_in(words[k].text)))
        if k < len(words) and not skip and not words[k].cut_before:
            continue
        start, stop = first, k
        while start < stop and words[start].text in _LEAD_INS:
            start += 1
        stop = next((j for j in range(start + 1, stop) if words[j].text in _LINKS), stop)
        if start < stop:
            found.append((start, stop))
        first = k + 1 if skip else k
    return found


def _unavailable(text: str) -> bool:
    return mentions_unavailable(text) or bool(_UNAVAILABLE_TOO.search(text))


def _denies(text: str) -> bool:
    return _unavailable(text) or bool(_DENIAL_START.match(text) or _NAHI.search(text))


def _scopes(line: str) -> list[tuple[str, bool, bool]]:
    """(piece, denied, unavailable) for each comma piece of a line. A denial covers its sentence up to an offering
    pivot (matching.clauses and _PIVOT) or a piece with a price and no denial of its own, so "We don't have mutton
    karahi, chicken handi or pulao" denies all three, while "We don't have mutton karahi, only chicken karahi" and
    "Mutton karahi is finished, chicken karahi nine hundred" offer chicken karahi."""
    found = []
    for clause in clauses(line):
        for scope in _PIVOT.split(clause):
            groups: list[list[str]] = []
            for piece in (p for p in scope.split(",") if p.strip()):
                if not groups or (_has_price(piece) and not _denies(piece)):
                    groups.append([])
                groups[-1].append(piece)
            for group in groups:
                text = ",".join(group)
                found += [(piece, _denies(text), _unavailable(text)) for piece in group]
    return found


def _parts(line: str) -> list[str]:
    return [piece for piece, _, _ in _scopes(line)]


def _runs(words: list[_Word], target: frozenset[str]):
    """(start, stop) of every contiguous run of words that normalises to the target name."""
    for i in range(len(words)):
        for j in range(i + 1, len(words) + 1):
            seen = _norm(words[i:j])
            if not seen <= target:
                break
            if seen == target:
                yield i, j


def _has_run(words: list[_Word], target: frozenset[str]) -> bool:
    return next(_runs(words, target), None) is not None


def _has_price(line: str) -> bool:
    """Whether the line gives an amount that could be a price: 10 or more, and not a time ("forty five minutes")."""
    kept: list[str] = []
    for token in line.split():
        if _TIME_UNIT.match(token):
            while kept and kept[-1][-1] not in ",.;!?" and (
                    amounts_in(kept[-1]) or kept[-1].lower() in _NUMBER_GLUE):
                kept.pop()
            continue
        kept.append(token)
    return any(a >= 10 for a in amounts_in(" ".join(kept)))


def _dishes(lines: list[str]) -> set[frozenset[str]]:
    """The dishes the agent's lines name: whole items ("Do you have chicken tikka boti?" names chicken tikka boti)."""
    return {_norm(words[a:b]) for line in lines for piece in _parts(line)
            for words in [_words(piece)] for a, b in _items(words)}


class HeardMenu:
    """Fed every line of the call in order; says whether a dish name is on the menu as heard."""

    def __init__(self) -> None:
        self._said: list[_Clause] = []  # every restaurant clause, in order
        self._asked: list[str] = []  # agent lines the restaurant has not answered yet
        self._affirmed: list[tuple[int, frozenset[str]]] = []  # (when, dish) the restaurant said yes to
        self._withdrawn: list[tuple[int, frozenset[str]]] = []  # (when, dish) answered with "sorry, it's finished"

    def restaurant_said(self, text: str) -> None:
        if not text.strip():
            return
        reply = []
        for piece, denied, unavailable in _scopes(text):
            words = _words(piece)
            reply.append(_Clause(len(self._said) + 1, piece, words, denied, unavailable, _items(words)))
            self._said.append(reply[-1])
        if not self._asked:
            return
        now = len(self._said)
        denied = any(c.denied for c in reply)
        price = _has_price(text)
        if _HOLD.match(text) and not price and not denied:
            return  # "one second, let me check": the answer comes in the next line
        if not denied and (_YES.match(text) or price):
            # a dish the reply names is decided by its own clause; a yes or a price answers the others
            self._affirmed.extend((now, dish) for dish in _dishes(self._asked)
                                  if not any(_has_run(c.words, dish) for c in reply))
        elif any(c.unavailable for c in reply) and all(
                w.text in _NO_DISH or w.text in _LEAD_INS or w.text in _LINKS for c in reply for w in c.words):
            # a bare "Sorry, it's finished" answers the dishes the agent just asked about or asked for
            self._withdrawn.extend((now, dish) for dish in _dishes([a for a in self._asked if _ASKING.search(a)]))
        self._asked = []

    def agent_said(self, text: str) -> None:
        self._asked.append(text)

    def check(self, name: str) -> str | None:
        """None if the dish is on the menu as heard; otherwise why not, to put in the tool refusal."""
        not_offered = f"'{name}' has not been offered by the restaurant. Ask what they have first."
        target = _norm(_words(name))
        if not target:
            return not_offered
        denied_at = max([c.at for c in self._said if c.unavailable and _has_run(c.words, target)]
                        + [at for at, dish in self._withdrawn if dish == target], default=0)

        def live(times: list[int]) -> bool:  # offered, and not said to be finished since
            return max(times, default=0) > denied_at

        offered = [c for c in self._said if not c.denied]
        if live([c.at for c in offered for a, b in c.items if _norm(c.words[a:b]) == target]):
            return None
        for c in offered:
            for a, b in c.items:
                if b - a <= _LONGEST_DISH and _norm(c.words[a:b]) != target and _has_run(c.words[a:b], target):
                    return f"Use the name as the restaurant said it: '{c.text[c.words[a].start:c.words[b - 1].end]}'."
        if live([c.at for c in offered if _has_run(c.words, target)]):
            return None
        if live([at for at, dish in self._affirmed if dish == target]):
            return None
        return not_offered
