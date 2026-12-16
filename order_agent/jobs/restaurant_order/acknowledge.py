"""A short "Okay." when a turn starts with a tool call, once per restaurant turn (2026-12-06).

Why: a turn that records a price or fee pays a second model request (0.65-0.8 s in voice-mode call
20261206-001122) before the bot says anything. A person says "Okay." while writing it down. No Pipecat here.

Only after something worth noting (Saif's second browser call, 20261206-165203): "Okay." after "what would you like
to order?" sounded mechanical, and the model's own "Okay." right after it came out as "Alright. Okay.".
"""

import re

from order_agent.model.rules import mentions_unavailable, none_said_in
from order_agent.model.spoken_numbers import amounts_in

WORDS = ("Okay.", "Alright.")
# The model's own next sentence may start with, or be only, the same kind of word: "Okay. Okay, and ..." is not said.
_LEADING = re.compile(r"^\s*(?:okay|ok|alright|all\s+right)\s*[,.!]\s*", re.I)
_FILLER_ONLY = re.compile(r"\s*(?:okay|ok|alright|all\s+right|sure)\s*[.!]?\s*", re.I)


def worth_acknowledging(line: str) -> bool:
    """A price, fee, total or time (an amount of 10 or more; "two biryani" is not), a "no fee/tax/minimum", or an
    item being unavailable."""
    return any(a >= 10 for a in amounts_in(line)) or bool(none_said_in(line)) or mentions_unavailable(line)


class Acknowledger:
    def __init__(self) -> None:
        self._turn_open = False  # the restaurant has spoken and the agent has not answered yet
        self._noteworthy = False  # something worth noting was said since the agent last spoke
        self._given = 0
        self._strip_next = False

    def restaurant_spoke(self) -> None:
        self._turn_open = True
        self._strip_next = False  # a filler dropped last turn must not swallow this turn's reply ("Sure.")

    def heard(self, line: str) -> None:
        if worth_acknowledging(line):
            self._noteworthy = True

    def agent_spoke(self) -> None:
        self._turn_open = False
        self._noteworthy = False

    def acknowledgement(self, tools: list[str], call_over: bool) -> str | None:
        if call_over or not self._turn_open or not self._noteworthy or "end_call" in tools:
            return None
        self._turn_open = False
        self._noteworthy = False
        self._strip_next = True
        word = WORDS[self._given % len(WORDS)]
        self._given += 1
        return word

    def after(self, text: str) -> str:
        """The sentence the agent says next: dropped if it is only a filler, else without a leading "Okay,"; this
        applies until the first sentence that is kept."""
        if not self._strip_next or not text.strip():
            return text
        if _FILLER_ONLY.fullmatch(text):
            return ""
        self._strip_next = False
        rest = _LEADING.sub("", text, count=1)
        return rest[:1].upper() + rest[1:] if rest.strip() else text
