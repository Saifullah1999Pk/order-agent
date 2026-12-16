"""Menu mode: which dishes are on the menu as heard, so the agent never plans a dish from its own general knowledge,
and the checks on the agent's plan (plan_refusal) before it becomes the brief's order.

A dish is on the menu as heard when a restaurant line offered it, or when the agent asked about it by name and the
restaurant's next answer affirmed it ("Do you have chicken karahi?" / "Yes, nine hundred"). Restaurant lines are
speech-to-text, so punctuation may be missing and prices are often in words.

Each line is cut into sentences, and each sentence into pieces at commas and offering pivots ("only", "but",
"we have", "there is"), and also where a negation (no / not / no more / we don't have) is followed by dish words
("Sorry sir | no mutton karahi"). Every piece is judged on its own text. It is sold out if it says so ("is
finished", "not available", "khatam") or has "nahi" anywhere: it denies every dish it names. It is negated if it
starts with such a negation: it denies the dishes whose words come right after it or after an "or"/"and" ("no
mutton karahi or chicken handi"), so "not spicy chicken karahi" denies no chicken karahi, and "no problem" is no
negation at all. Otherwise it is offering (a price, a yes, or right after a pivot) or neutral. A piece whose denial
comes before its first dish word carries the denial on to the neutral pieces after it in the sentence ("We don't
have mutton karahi, chicken handi or pulao"); a piece whose denial comes after the dish does not ("Mutton karahi
nahi, chicken karahi hai"). Only a dish a piece denies on its own text loses an earlier offer.

Pieces are cut into items at "and"/"or" and at prices, dropping lead-ins ("we have", "there's") and anything from a
linking word on ("is nine hundred", "comes with naan"). A planned name that is part of a longer item the restaurant
offered ("chicken tikka" for "chicken tikka boti") is refused, so later read-back matching stays exact, unless the
restaurant also said that name as an item of its own. A section label ("Shakes: oreo Rs 550, mango Rs 500") is not
part of an item: the items under it are offered as said and with the label's noun added ("mango shake").

Must not import rules.py: the rules engine imports this module.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from order_agent.model.matching import mentions_unavailable, normalise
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
    "aap", "ap", "no", "not", "nope", "sorry", "unfortunately", "bhai", "madam", "don", "doesn", "more",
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
# A negation anywhere in a piece; followed by dish words it denies them ("sorry sir no salad"). "No problem" is none.
_NEGATION = (r"\b(?:no\s+more|nope|no|not|(?:we\s+)?(?:don['’]?t|do\s+not)\s+have)\b"
             r"(?!\W*(?:problem|problems|worries|worry|issue|issues|thanks|thank)\b)")
_NEGATION_WORD = re.compile(_NEGATION, re.I)
# A reply that opens with a no answers no: it affirms nothing ("No, we have chicken karahi for 900").
_NO_ANSWER = re.compile(
    _FILLER + r"(?:(?:sorry|sir|bhai|actually|unfortunately|today)\b\W*)*(?:ji\s+)?(?:nahin?\b|" + _NEGATION + ")",
    re.I,
)
# A remark about what comes with the dish, not a different dish on offer: everything after "with" / "including"
# ("chicken karahi with naan"), and the one item right next to "free" / "extra" / "separate" / "included" ("naan is
# free", "raita fifty extra", "extra spicy"). The other dish in the piece still counts ("Chicken handi extra spicy").
_ADD_ON_FROM = frozenset({"with", "including"})
_ADD_ON_MARKS = frozenset({"free", "extra", "separate", "separately", "included"})
# The restaurant asking back ("how many?", "kitni chahiye?"): the words from here on offer no dish. The words before
# still count ("Chicken karahi nine hundred, how many?" offers chicken karahi).
_FOLLOW_UP = frozenset({"kitni", "kitne", "kitna"})
_NAHI = re.compile(r"\bnahin?\b", re.I)  # Roman Urdu "not": "mutton karahi nahi", "aaj nahi", "nahi milti"
# Said unavailable, beyond matching.mentions_unavailable (kept local so rules.py's callers do not change).
_UNAVAILABLE_TOO = re.compile(
    r"\b(?:not\s+there|(?:don['’]?t|do\s+not)\s+make|nahin?\s+(?:milegi|milega|hai)|khatam)\b", re.I
)
_SENTENCE = re.compile(r"[.?!;]+")
# Words after which the restaurant offers something (the pivot itself is dropped from the piece).
_PIVOT = re.compile(
    r"\b(?:but|however|although|though|only|instead|sirf|we\s+have|we(?:\s+|['’])ve\s+got"
    r"|we\s+can\s+(?:give|offer|do|make)|there\s+is|there['’]s)\b",
    re.I,
)
_YES = re.compile(_FILLER + r"(?:yes|yeah|ji|haan|han|sure|we\s+do|available)\b", re.I)
_HOLD = re.compile(  # only at the start of the reply: "Wait time is long but yes" is an answer
    _FILLER + r"(?:(?:yes|yeah|ji|haan|han|sure|sir|sorry)\b\W*)*"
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
    "both", "dono", "all", "plate", "gst", "tax", "delivery", "charges", "charge", "fee", "fees", "per", "plus",
    "each", "rupees", "rs", "bilkul", "zaroor", "zarur",
})
# A section label opening a list is not part of the first item's name: "<words>:" ("Shakes: oreo Rs 550, mango Rs
# 500"), or a piece that is only "in <words>" / "for <words>" ("In shakes we have ...", "For cookies, ..."). The items
# after it in the line are offered as said and with the label's last word added ("mango shake"; scored run
# 20261213-161822 menu_crumble).
_COLON_LABEL = re.compile(r"^\W*((?:[a-z]+\s+){0,4}[a-z]+)\s*:", re.I)
_IN_FOR_LABEL = re.compile(r"^\W*(?:in|for)\s+((?:[a-z]+\s+){0,2}[a-z]+)\W*$", re.I)
# Label words that name no kind of dish, so add no noun ("Prices: ...", "For delivery, ...").
_NO_SECTION = frozenset({
    "menu", "price", "prices", "option", "options", "special", "specials", "item", "items", "dish", "dishes", "list",
    "food", "delivery", "today", "now", "fee", "fees", "tax", "charges", "rate", "rates",
})
# Words that open a list inside an item: the item starts after them ("Other spicy options include chicken tikka Rs
# 650"; scored run 20261213-161822 menu_sold_out_replan).
_LIST_OPENERS = frozenset({"include", "includes"})
_TIME_UNIT = re.compile(r"^(?:minutes?|mins?|seconds?|secs?|hours?|hrs?)\W*$", re.I)
_NUMBER_GLUE = frozenset({"and", "a", "an", "half", "to", "or"})  # "an hour and a half", "thirty to forty minutes"


@dataclass(frozen=True)
class _Word:
    text: str  # lowercase, contraction ending dropped
    start: int  # span in the piece it came from
    end: int
    cut_before: bool  # a digit, & or / between this word and the one before


@dataclass(frozen=True)
class _Piece:
    at: int  # when it was said: pieces are counted through the call
    text: str
    words: list[_Word]
    sold_out: bool  # "mutton karahi is finished", "mutton karahi nahi": denies every dish it names
    negated_from: tuple[int, ...]  # "no mutton karahi or chicken handi": the words the denied dishes start at
    denied: bool  # offers nothing: sold out, negated, or neutral after a carried denial
    items: list[tuple[int, int]]  # (start, stop) in words of each item it offers
    section: str | None = None  # the noun of the section label the piece is under ("shakes"), if any

    def names(self, a: int, b: int) -> list[frozenset[str]]:
        """The names item (a, b) is offered under: as said, and with its section's noun ("mango", "mango shake")."""
        said = _norm(self.words[a:b])
        return [said, said | normalise(self.section)] if self.section else [said]

    def denies(self, target: frozenset[str]) -> bool:
        """Whether the piece says on its own text that this dish is not there; only this withdraws an offer."""
        if self.sold_out:
            return _has_run(self.words, target)
        return any(i in self.negated_from for i, _ in _runs(self.words, target))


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


def _items(words: list[_Word], breaks: frozenset[str] = frozenset()) -> list[tuple[int, int]]:
    """(start, stop) of each item named in a piece: the parts between joiners, numbers and any `breaks` words,
    without lead-ins and with nothing from a linking word on."""
    found, first = [], 0
    for k in range(len(words) + 1):
        skip = k < len(words) and (words[k].text in _JOINERS or words[k].text in breaks
                                   or bool(amounts_in(words[k].text)))
        if k < len(words) and not skip and not words[k].cut_before:
            continue
        start, stop = first, k
        while start < stop and words[start].text in _LEAD_INS:
            start += 1
        start = max([start, *(j + 1 for j in range(start, stop) if words[j].text in _LIST_OPENERS)])
        stop = next((j for j in range(start + 1, stop) if words[j].text in _LINKS), stop)
        if start < stop:
            found.append((start, stop))
        first = k + 1 if skip else k
    return found


def _unavailable(text: str) -> bool:
    return mentions_unavailable(text) or bool(_UNAVAILABLE_TOO.search(text))


def _negation_cuts(text: str) -> list[int]:
    """Where a negation followed by dish words starts ("Sorry sir | no mutton karahi"; not "not available")."""
    cuts = []
    for m in _NEGATION_WORD.finditer(text):
        rest = [w for w in _words(text[m.end():]) if w.text not in _LEAD_INS]
        if rest and not _names_nothing(rest[0]):
            cuts.append(m.start())
    return cuts


def _sentence_pieces(sentence: str) -> list[tuple[str, bool, bool]]:
    """(piece, comes right after a pivot, starts with a negation) for each piece of a sentence: split at pivots,
    commas and negations."""
    found, pos, after_pivot = [], 0, False
    for m in [*_PIVOT.finditer(sentence), None]:
        chunk = sentence[pos:m.start() if m else len(sentence)]
        first = True
        for comma_piece in chunk.split(","):
            cuts = _negation_cuts(comma_piece)
            for a, b in zip([0, *cuts], [*cuts, len(comma_piece)]):
                if comma_piece[a:b].strip():
                    found.append((comma_piece[a:b], after_pivot and first, a in cuts))
                    first = False
        if m:
            pos, after_pivot = m.end(), True
    return found


def _denial_in(text: str) -> bool:
    return bool(_NEGATION_WORD.search(text)) or _unavailable(text) or bool(_NAHI.search(text))


def _section_label(text: str) -> tuple[int, str | None] | None:
    """(where the label ends, its noun or None) if the piece opens with a section label, else None."""
    m = _COLON_LABEL.match(text) or _IN_FOR_LABEL.match(text)
    if not m:
        return None
    named = [w.text for w in _words(m.group(1)) if w.text not in _LEAD_INS]
    if len(named) > 3 or amounts_in(m.group(1)) or (not named and m.re is _IN_FOR_LABEL):
        return None
    return m.end(), named[-1] if named and named[-1] not in _NO_SECTION else None


def _pieces(line: str, at: int = 0) -> list[_Piece]:
    """Every piece of a line, judged on its own text; a denial said before a piece's first dish word carries on to the
    neutral pieces after it in the same sentence. Pieces are numbered from at + 1. A section label is left out of the
    piece's words, and its noun goes with the pieces after it in the line."""
    found: list[_Piece] = []
    section: str | None = None
    for sentence in _SENTENCE.split(line):
        carried = False  # a denial said before the dishes is still in force
        for text, after_pivot, negated in _sentence_pieces(sentence):
            label = _section_label(text)
            if label:
                section = label[1]
            words = _words(" " * label[0] + text[label[0]:] if label else text)
            sold_out = _unavailable(text) or bool(_NAHI.search(text))
            itself = sold_out or negated
            offers = not itself and (after_pivot or _has_price(text) or bool(_YES.match(text)))
            denied = itself or (carried and not offers)
            first_dish = next((w for w in words if not _names_nothing(w)), None)
            carries = negated or _denial_in(text[:first_dish.start] if first_dish else text)
            carried = (carries and not offers) or (denied and not itself)
            negated_from = tuple(a for a, _ in _items(words)) if negated else ()
            found.append(_Piece(at + len(found) + 1, text, words, sold_out, negated_from, denied,
                                [] if denied else _items(words), section))
    return found


def _parts(line: str) -> list[str]:
    return [piece.text for piece in _pieces(line)]


def _names_nothing(word: _Word) -> bool:
    return word.text in _NO_DISH or word.text in _LEAD_INS or word.text in _LINKS


def _names_no_dish(piece: _Piece) -> bool:
    return all(_names_nothing(w) for w in piece.words)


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


def _offers_another(piece: _Piece, dish: frozenset[str]) -> bool:
    """Whether a reply piece offers a dish other than the one asked about ("Chicken karahi nine hundred" when mutton
    karahi was asked about). Words of the asked dish ("karahi nine hundred"), non-dish words ("per plate"), a
    follow-up question ("how many?") and the add-on part ("with naan", "naan is free") do not count."""
    if piece.denied:
        return False
    w = piece.words
    cut = next((i for i in range(len(w)) if w[i].text in _ADD_ON_FROM or w[i].text in _FOLLOW_UP
                or (w[i].text == "how" and i + 1 < len(w) and w[i + 1].text == "many")), len(w))
    words = w[:cut]
    items = _items(words, _ADD_ON_MARKS)
    add_ons = set()
    for mark in (i for i, w in enumerate(words) if w.text in _ADD_ON_MARKS):
        after = next((it for it in items if it[0] == mark + 1), None)  # "extra spicy", "free naan"
        before = next((it for it in reversed(items) if it[1] <= mark), None)  # "naan is free", "raita fifty extra"
        add_ons.add(after or before)
    return any((a, b) not in add_ons and not all(_names_nothing(w) for w in words[a:b])
               and not _norm(words[a:b]) <= dish for a, b in items)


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


def is_hold(line: str) -> bool:
    """"One second, let me check": the answer comes in a later line."""
    return (bool(_HOLD.match(line)) and not _has_price(line)
            and not any(c.denied for c in _pieces(line)))


def _dishes(lines: list[str]) -> set[frozenset[str]]:
    """The dishes the agent's lines name: whole items ("Do you have chicken tikka boti?" names chicken tikka boti).
    A one-word item joined to a longer one shares its last word: "chicken and mutton karahi" names chicken karahi."""
    found = set()
    for line in lines:
        for piece in _parts(line):
            words = _words(piece)
            items = _items(words)
            for (a, b), (c, d) in zip(items, items[1:]):
                if b - a == 1 and d - c > 1 and c == b + 1 and words[b].text in _JOINERS:
                    found.add(_norm([words[a], words[d - 1]]))
            found |= {_norm(words[a:b]) for a, b in items}
    return found


class HeardMenu:
    """Fed every line of the call in order; says whether a dish name is on the menu as heard."""

    def __init__(self) -> None:
        self._said: list[_Piece] = []  # every restaurant piece, in order
        self._asked: list[str] = []  # agent lines the restaurant has not answered yet
        self._affirmed: list[tuple[int, frozenset[str]]] = []  # (when, dish) the restaurant said yes to
        self._withdrawn: list[tuple[int, frozenset[str]]] = []  # (when, dish) answered with "sorry, it's finished"

    def restaurant_said(self, text: str) -> None:
        if not text.strip():
            return
        reply = _pieces(text, len(self._said))
        if not reply:
            return
        self._said.extend(reply)
        if not self._asked:
            return
        now = len(self._said)
        if is_hold(text):
            return  # the answer comes in the next line
        bare_sold_out = [c for c in reply if _unavailable(c.text) and _names_no_dish(c)]
        yes = bool(_YES.match(text))
        priced = any(not c.denied and _has_price(c.text) for c in reply)

        def affirmed(dish: frozenset[str]) -> bool:
            # a yes or a price affirms each dish asked about, unless the reply denies it or offers a different dish
            return not any((c.denied and _has_run(c.words, dish)) or _offers_another(c, dish) for c in reply)

        if (yes or priced) and not _NO_ANSWER.match(text) and not bare_sold_out:
            self._affirmed.extend((now, dish) for dish in _dishes(self._asked) if affirmed(dish))
        elif bare_sold_out and all(_names_no_dish(c) for c in reply):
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
        denied_at = max([c.at for c in self._said if c.denies(target)]
                        + [at for at, dish in self._withdrawn if dish == target], default=0)

        def live(times: list[int]) -> bool:  # offered, and not said to be finished since
            return max(times, default=0) > denied_at

        offered = [c for c in self._said if not c.denied]
        if live([c.at for c in offered for a, b in c.items if target in c.names(a, b)]):
            return None
        # A name the restaurant said as a whole item anywhere is not a shortened one, even if a longer item holds it
        # ("chicken tikka" beside "chicken tikka boti"; scored run 20261213-161822 menu_sold_out_replan).
        whole = any(target in c.names(a, b) for c in self._said for a, b in _items(c.words))
        for c in [] if whole else offered:
            for a, b in c.items:
                said = c.text[c.words[a].start:c.words[b - 1].end]
                if (b - a <= _LONGEST_DISH and _norm(c.words[a:b]) != target and _has_run(c.words[a:b], target)
                        and ":" not in said):
                    return f"Use the name as the restaurant said it: '{said}'."
        if live([c.at for c in offered if _has_run(c.words, target)]):
            return None
        if live([at for at, dish in self._affirmed if dish == target]):
            return None
        return not_offered


@dataclass(frozen=True)
class PlanLine:
    """One item of the agent's plan: the name as the restaurant said it, and the price the restaurant said (a live call's plan needs one on every line; substitutes need none)."""

    name: str
    quantity: int
    unit_price_pkr: Decimal | None = None
    optional: bool = False
    substitutes: tuple[str, ...] = ()


MAX_PLAN_QUANTITY = 10


def plan_refusal(
    lines: list[PlanLine],
    menu: HeardMenu,
    budget: Decimal,
    avoid_rule: Callable[[str], str | None],
    unheard_price: Callable[[Decimal], str | None],
    price_lock: Mapping[frozenset[str], tuple[str, Decimal]],
    fees: Decimal = Decimal(0),
    minimum: Decimal | None = None,
    unknown: Sequence[str] | None = None,
    give_up: str = "end the call as not_ordered",
    unclear: Callable[[str], str] = lambda name: "",
) -> str | None:
    """Why a plan is refused, or None to accept it. The rules engine passes its own checks in: `avoid_rule` (the
    brief's avoid rule a name breaks, as add_item checks it), `unheard_price` (the refusal for a price the restaurant
    has not said) and the prices the restaurant already stated (the price lock). `fees` is the delivery fee and tax
    recorded so far (0 until set_fees records them): the budget covers them too. `minimum` is the recorded minimum
    order (None until set_minimum_order records one): a fully priced plan's required food must reach it.

    `unknown` is None for a session that does not listen (no live-call rules). In a live call it lists which of the
    delivery fee, tax and minimum order are not known yet: then every line needs the price the restaurant said, and
    all three must be known, before a plan is accepted, so the budget check covers the whole all-in total before the
    agent says its order (Saif's live calls 2026-12-10: the agent planned unpriced, said its order, asked prices
    after, and the budget problems came up only then). Substitutes need no price. `give_up` is how a live plan
    refusal says to end the call when nothing offered fits (the exact goodbye code ends the call on); `unclear` is
    the way out for an item whose price the restaurant could not make clear (a total only, a bundle, a price speech
    to text garbled), added to its price refusal once asked about in two restaurant turns."""
    if not isinstance(lines, list) or not lines:
        return "Refused: the plan is empty. Choose at least one item the restaurant offered, then call plan_order."
    seen: set[frozenset[str]] = set()
    for line in lines:
        if not isinstance(line, PlanLine) or not isinstance(line.name, str):
            return "Refused: each item in the plan needs a name and a quantity."
        if not isinstance(line.substitutes, (tuple, list)) or not all(isinstance(s, str) for s in line.substitutes):
            return f"Refused: the substitutes of '{line.name}' must be a list of item names, or left out."
        quantity = line.quantity
        if not isinstance(quantity, int) or isinstance(quantity, bool) or not 1 <= quantity <= MAX_PLAN_QUANTITY:
            return (f"Refused: the quantity of '{line.name}' must be a whole number from 1 to {MAX_PLAN_QUANTITY}. "
                    "Plan a quantity in that range.")
        for name in (line.name, *line.substitutes):
            key = normalise(name)
            if key in seen:
                return (f"Refused: '{name}' is in the plan twice (as an item or a substitute). List each item once, "
                        "with its full quantity.")
            seen.add(key)
            if rule := avoid_rule(name):
                return f"Refused: '{name}' breaks your '{rule}' rule. Do not plan it; choose another item."
            if reason := menu.check(name):
                return f"Refused: {reason}"
        price = line.unit_price_pkr
        if price is None:
            continue
        if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
            if unknown is not None:  # live: a plan line needs its price, so do not point at leaving it out
                return (f"Refused: the price of '{line.name}' must be a number greater than zero. Ask the restaurant the "
                        f"price of one {line.name}, then plan with what they say.")
            return (f"Refused: the price of '{line.name}' must be a number greater than zero. Leave the price out if "
                    "the restaurant has not said it.")
        if refusal := unheard_price(price):
            return refusal + unclear(line.name)
        locked = price_lock.get(normalise(line.name))
        if locked and locked[1] != price:
            if unknown is not None:
                return f"Refused: the restaurant already said {locked[0]} is {locked[1]:f} PKR. Plan it at that price."
            return (f"Refused: the restaurant already said {locked[0]} is {locked[1]:f} PKR. Plan it at that price, or "
                    "leave the price out.")
    if all(line.optional for line in lines):
        return "Refused: every item in the plan is optional. Plan at least one item as not optional."
    unpriced = [ln.name for ln in lines if ln.unit_price_pkr is None]
    if unknown is not None and (refusal := _unknown_refusal(unpriced, list(unknown))):
        return refusal + "".join(unclear(name) for name in unpriced)
    # The priced required lines alone; unpriced ones cost something too, so over budget here is over budget for sure.
    cost = sum((ln.quantity * ln.unit_price_pkr for ln in lines if not ln.optional and ln.unit_price_pkr is not None),
               Decimal(0))
    all_in = fees > 0 or unknown is not None  # the fees are known (perhaps none): the total is all-in
    fee_text = f" and the delivery fee and tax (Rs {fees:f})" if all_in else " before fees"
    # A live plan is refused before any cart tool runs, so no cart refusal's way out is reached: the plan says it.
    end = "." if unknown is None else f"; only if nothing they offered fits your budget, {give_up}."
    # Live call 20261214-164932: 2 tikka + a karahi was 150 over, and the agent dropped the karahi. Asked again ten times
    # each, Gemini re-planned 7 times with "Choose fewer or cheaper items" (3 times it only talked) and 10 with this.
    change = ("Choose fewer or cheaper items" if unknown is None else
              "A plan can still change: lower a quantity first, then swap or drop an item")
    if all_in and cost + fees > budget:  # scored run 20261210-044437 menu_bundu_khan: planned 2890 + 400 fees > 3000
        return (f"Refused: Plan costs Rs {cost + fees:f} with the delivery fee and tax (Rs {fees:f}); your budget is "
                f"Rs {budget:f}. {change}{end}")
    if cost > budget:
        return f"Refused: Plan costs Rs {cost:f} before fees; your budget is Rs {budget:f}. Choose fewer or cheaper items."
    # Optional lines too: dropped after the order was said, they confused the restaurant (live call 20261210-120956).
    optional = [ln for ln in lines if ln.optional and ln.unit_price_pkr is not None]
    with_optional = cost + sum((ln.quantity * ln.unit_price_pkr for ln in optional), Decimal(0))
    if optional and with_optional + fees > budget:
        names = _join([ln.name for ln in optional])
        return (f"Refused: Plan costs Rs {with_optional + fees:f} with the optional {names}{fee_text}; your budget is "
                f"Rs {budget:f}. Drop {names} or choose cheaper items.")
    required = [ln for ln in lines if not ln.optional]
    if minimum and all(ln.unit_price_pkr is not None for ln in required) and cost < minimum:
        return (f"Refused: Plan food is Rs {cost:f}, below the Rs {minimum:f} minimum. Add items the restaurant offered "
                f"to reach it within your budget{end}")
    return None


def _join(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _unknown_refusal(unpriced: list[str], charges: list[str]) -> str | None:
    """A live call's plan before the prices or the delivery fee, tax and minimum order are known."""
    if unpriced and charges:
        return (f"Refused: ask the restaurant the price of {_join(unpriced)}, and about the {_join(charges)} (one "
                "question), record them, then call plan_order with the prices they said. Do not say your order yet.")
    if unpriced:
        return (f"Refused: ask the restaurant the price of {_join(unpriced)} first, then call plan_order with the prices "
                "they said. Do not say your order yet.")
    if charges:
        return (f"Refused: ask about the {_join(charges)} first (one question), record {'it' if len(charges) == 1 else 'them'}, "
                "then plan. Do not say your order yet.")
    return None
