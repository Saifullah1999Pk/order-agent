"""Is it a voicemail? Decided by code from the words of its greeting (spec 012 FR-006, decision 6).

Only the first lines of a call are looked at, joined, since the recogniser may cut a greeting anywhere. The phrases are
ones a machine says about the call itself: a person who says "leave it with me", or asks whether you want to leave a
message, is not a voicemail."""

from __future__ import annotations

import re

FIRST_LINES = 4

_MACHINE = re.compile(
    r"""
      \b(?<!want\sto\s)(?<!like\sto\s)(?:leave|record)\s(?:me\s|us\s)?(?:a|your)\s(?:\w+\s)?message\b
    | \b(?:after|at|following)\sthe\s(?:tone|beep)\b
    | \bleave\s(?:me\s|us\s)?your\s(?:name|number)\b
    | \bvoice\s?mail\b | \bvoice\smessage\ssystem\b
    | \b(?:can't|cannot|can\snot|unable\sto|not\sable\sto|not\savailable\sto)\s
        (?:take\syour\scall|answer\s(?:your\scall|the\sphone)|come\sto\sthe\sphone)\b
    | \b(?:number|person|customer|subscriber)\s(?:that\s)?you\s(?:have\s|are\s)?
        (?:dialled|dialed|called|calling|trying\sto\s(?:reach|call))\s(?:is|has|cannot)\b
    """,
    re.VERBOSE,
)


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^\w' ]", " ", text.lower().replace("’", "'")).split())


class VoicemailScreen:
    """One call's check; ``found`` stays true once a greeting was recognised."""

    def __init__(self) -> None:
        self._lines: list[str] = []
        self.found = False

    def heard(self, text: str) -> bool:
        """True when this line completes a voicemail greeting."""
        words = _plain(text)
        if self.found or not words or len(self._lines) >= FIRST_LINES:
            return False
        self._lines.append(words)
        self.found = _MACHINE.search(" ".join(self._lines)) is not None
        return self.found
