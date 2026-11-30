"""What the agent may say out loud: never text that looks like code or log output (spec 003, FR-002).

Why: in run 20261127-235449 (price_over_budget, attempt 2) the LLM produced, and the bot spoke,
"oz.py:1: UserWarning: The order is over budget (2900 PKR > 2500 PKR budget)...". No such text exists
in our code or logs: the LLM made it up. Phone speech never contains file names, exception names,
tool names, brackets or comparison signs, so a sentence that does is dropped, not spoken.
"""

import re
from collections.abc import Callable

from loguru import logger

from order_agent.model.rules import OVER_BUDGET_GOODBYE

_CODE_LIKE = re.compile(
    r"\b\w+\.(?:py|js|json|ya?ml|log)\b"  # a file name
    r"|\b\w*(?:Warning|Error|Exception)\s*:"  # UserWarning:, RuntimeError:
    r"|\bTraceback\b"
    r"|\b[A-Za-z]+_[A-Za-z_]+\b"  # an identifier such as set_fees or not_ordered
    r"|[{}\[\]<>=`]"  # brackets, comparison and assignment signs, backticks
)


_PHONE = re.compile(r"\+?\d[\d \-]{8,}\d")


def speak_phone_numbers(text: str) -> str:
    """Spell phone numbers digit by digit, so the TTS does not read "0300-0000000" as one huge number.

    Why: in audio run 20261130-134155 the restaurant heard "3,000,000,000,000". Only runs of 10 or more digits
    joined by spaces or dashes count; amounts ("2,250", "Rs 2700") are left alone.
    """

    def spell(match: re.Match) -> str:
        run = match.group(0)
        if sum(ch.isdigit() for ch in run) < 10:
            return run
        groups = [g for g in re.split(r"[ \-]+", run) if g]
        return ", ".join(("+" + " ".join(g[1:])) if g.startswith("+") else " ".join(g) for g in groups)

    return _PHONE.sub(spell, text)


def looks_like_code(text: str) -> bool:
    """Whether text looks like code or log output rather than something a person says on the phone."""
    return bool(_CODE_LIKE.search(text))


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


# Pipecat hands the transform one sentence at a time, so the goodbye line is matched sentence by sentence.
_GOODBYE_SENTENCES = {_norm(s) for s in re.findall(r"[^.!?]+[.!?]", OVER_BUDGET_GOODBYE)}


class SpokenTextGuard:
    """One call's text transform: drops code-like text (FR-002) and repeats of the goodbye line (FR-005).

    Why FR-005: in run 20261128-161356 the LLM said the goodbye line once per tool round (2-3 times),
    because Pipecat runs the LLM again after each tool result. Only the goodbye line is limited to once:
    other repeats are kept, since the bot may need to repeat itself when the restaurant asks.
    """

    def __init__(self, on_goodbye: Callable[[], None] | None = None, on_spoken: Callable[[str], None] | None = None) -> None:
        self._said: set[str] = set()
        self._on_spoken = on_spoken  # spec 006: every sentence that is actually said
        self._on_goodbye = on_goodbye  # spec 003 H2: called once, when the whole goodbye line has been said
        self._reported = False

    async def __call__(self, text: str, text_type: str) -> str:
        text = speak_phone_numbers(await spoken_text_transform(text, text_type))
        key = _norm(text)
        if key in _GOODBYE_SENTENCES:
            if key in self._said:
                logger.info(f"Dropped a repeat of the goodbye line: {text!r}")
                return ""
            self._said.add(key)
            if self._said >= _GOODBYE_SENTENCES and not self._reported and self._on_goodbye is not None:
                self._reported = True
                self._on_goodbye()
        if text.strip() and self._on_spoken is not None:
            self._on_spoken(text)
        return text


async def spoken_text_transform(text: str, text_type: str) -> str:
    """A Pipecat text transform: drops a code-like sentence (an empty result is not spoken or recorded)."""
    if looks_like_code(text):
        logger.warning(f"Dropped code-like LLM text instead of speaking it: {text!r}")
        return ""
    return text
