"""Is it a voicemail? Decided by code from the words of its greeting (spec 012 FR-006, decision 6).

Every line is looked at until a person has answered the agent (LineWatch decides that). One phrase that only a machine
says is enough. Phrases a person may say too ("leave your number", "our voicemail was on") are weak: it takes two
different ones. The recogniser may cut a greeting anywhere, so the lines are joined; a question is left out, since a
machine asks none."""

from __future__ import annotations

import re

_CANNOT = r"(?:can't|cannot|can not|unable to|not able to|not available to)"

_STRONG = tuple(re.compile(pattern) for pattern in (
    r"\b(?:after|at|following) the (?:tone|beep)\b",
    r"\bvoice mess\w+ (?:system|service)\b",
    r"\bautomat\w+ (?:voice|answering)\b",
    r"\b(?:reached|welcome to|this is) (?:the |a |our )?(?:voice ?mail|answering machine)\b",
    rf"\b{_CANNOT} (?:take|answer) your call\b",
    r"\b(?:no ?one|nobody) (?:is|are) (?:\w+ )?available to (?:take|answer)\b",
    rf"\b(?:we|we're|we are|i|i'm|i am|no ?one|nobody)(?: \w+)? {_CANNOT} (?:come to|get to|answer|pick up) the phone\b",
    rf"\b(?:we|i) {_CANNOT} (?:come to|get to|answer|pick up) the phone\b",
    r"\b(?:number|person|customer|subscriber) (?:that )?you(?:'re|'ve| are| have)? "
    r"(?:dialled|dialed|called|calling|trying to (?:reach|call)) (?:is|has|cannot)(?: \w+){0,2}? "
    r"(?:not|unavailable|powered|switched|off|disconnected|busy|changed|be reached)\b",
))
_WEAK = tuple(re.compile(pattern) for pattern in (
    r"\bleave (?:me |us )?your (?:name|number|phone number|contact)\b",
    r"\b(?:voice ?mail|answering machine)\b",
    r"\bnot available (?:right now|at the moment|at this time)\b",
    r"\b(?:call you back|get back to you|return your call)\b",
))
_MESSAGE = re.compile(r"\b(?:leave|record) (?:me |us )?(?:a|your) (?:\w+ ){0,3}?message\b")
# "would you like to leave a message", "did you leave a message", also without their question mark
_ASKED = re.compile(r"\b(?:did|do|does|can|could|would|will|shall|should) (?:you|i|we|he|she|they)(?: \w+){0,3} $")


def _statements(line: str) -> str:
    """The line in plain lower-case words, without its questions."""
    sentences = re.findall(r"[^.?!]+[.?!]*", line.lower().replace("\u2019", "'"))
    words = " ".join(s for s in sentences if not s.endswith("?"))
    return " ".join(re.sub(r"[^\w' ]", " ", words).split())


def _stated(pattern: re.Pattern, text: str) -> bool:
    """The phrase is there, and not as something one person asks another."""
    return any(not _ASKED.search(text[:found.start()]) for found in pattern.finditer(text))


def _machine(text: str) -> bool:
    return (any(pattern.search(text) for pattern in _STRONG) or _stated(_MESSAGE, text)
            or sum(_stated(pattern, text) for pattern in _WEAK) >= 2)


class VoicemailScreen:
    """One call's check; ``found`` stays true once a greeting was recognised."""

    def __init__(self) -> None:
        self._text = ""
        self._person = False
        self.found = False

    def person(self) -> None:
        """A person is on the line: stop looking."""
        self._person = True

    def heard(self, line: str) -> bool:
        """True when this line completes a voicemail greeting."""
        if self.found or self._person:
            return False
        self._text = f"{self._text} {_statements(line)}".strip()
        self.found = _machine(self._text)
        return self.found
