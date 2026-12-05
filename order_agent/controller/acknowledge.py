"""A short "Okay." when a turn starts with a tool call, once per restaurant turn (2026-12-06).

Why: a turn that records a price or fee pays a second model request (0.65-0.8 s in voice-mode call
20261206-001122) before the bot says anything. A person says "Okay." while writing it down. No Pipecat here.
"""

import re

WORDS = ("Okay.", "Alright.")
# The model's own next sentence may start with the same word: "Okay. Okay, and ..." is not said.
_LEADING = re.compile(r"^\s*(?:okay|ok|alright|all\s+right)\s*[,.!]\s*", re.I)


class Acknowledger:
    def __init__(self) -> None:
        self._turn_open = False  # the restaurant has spoken and the agent has not answered yet
        self._given = 0
        self._strip_next = False

    def restaurant_spoke(self) -> None:
        self._turn_open = True

    def agent_spoke(self) -> None:
        self._turn_open = False

    def acknowledgement(self, tools: list[str], call_over: bool) -> str | None:
        if call_over or not self._turn_open or "end_call" in tools:
            return None
        self._turn_open = False
        self._strip_next = True
        word = WORDS[self._given % len(WORDS)]
        self._given += 1
        return word

    def after(self, text: str) -> str:
        """The sentence the agent says next, without a second "Okay," at its start (only right after one)."""
        if not self._strip_next or not text.strip():
            return text
        self._strip_next = False
        rest = _LEADING.sub("", text, count=1)
        return rest[:1].upper() + rest[1:] if rest.strip() else text
