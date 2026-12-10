"""What the agent may say out loud: never text that looks like code or log output (spec 003, FR-002).

Why: in run 20261127-235449 (price_over_budget, attempt 2) the LLM produced, and the bot spoke,
"oz.py:1: UserWarning: The order is over budget (2900 PKR > 2500 PKR budget)...". No such text exists
in our code or logs: the LLM made it up. Phone speech never contains file names, exception names,
tool names, brackets or comparison signs, so a sentence that does is dropped, not spoken.
"""

import re
from collections.abc import Callable

from loguru import logger

from order_agent.model.rules import MISMATCH_GOODBYE, NO_PRICES_GOODBYE, ORDER_GOODBYE, OVER_BUDGET_GOODBYE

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


# Pipecat hands the transform one sentence at a time, so each goodbye line is matched sentence by sentence.
def _sentences(line: str) -> frozenset[str]:
    return frozenset(_norm(s) for s in re.findall(r"[^.!?]+[.!?]", line))


_OVER_BUDGET = _sentences(OVER_BUDGET_GOODBYE)
_MISMATCH = _sentences(MISMATCH_GOODBYE)
_ORDER = _sentences(ORDER_GOODBYE)  # spec 009
_NO_PRICES = _sentences(NO_PRICES_GOODBYE)  # menu mode: prices the restaurant could not make clear
_GOODBYE_SENTENCES = _OVER_BUDGET | _MISMATCH | _ORDER | _NO_PRICES


class SpokenTextGuard:
    """One call's text transform: drops code-like text (FR-002), spells phone numbers digit by digit, drops repeats
    of the goodbye lines (FR-005), and reports each goodbye line once it has been said in full (H2).

    Why FR-005: in run 20261128-161356 the LLM said the goodbye line once per tool round (2-3 times), because
    Pipecat runs the LLM again after each tool result. Only the goodbye lines are limited to once: other repeats
    are kept, since the bot may need to repeat itself when the restaurant asks.
    """

    def __init__(
        self,
        on_goodbye: Callable[[], None] | None = None,
        on_spoken: Callable[[str], None] | None = None,
        on_mismatch_goodbye: Callable[[], None] | None = None,
        on_order_goodbye: Callable[[], None] | None = None,
        rewrite: Callable[[str], str] | None = None,
        on_no_prices_goodbye: Callable[[], None] | None = None,
    ) -> None:
        self._rewrite = rewrite  # e.g. no second "Okay," right after the spoken acknowledgement (2026-12-06)
        self._said: set[str] = set()
        self._on_spoken = on_spoken  # spec 006: every sentence that is actually said
        # spec 003 H2 / spec 009: called once each, when the whole over-budget / mismatch / closing line has been said
        self._lines = [(_OVER_BUDGET, on_goodbye), (_MISMATCH, on_mismatch_goodbye), (_ORDER, on_order_goodbye),
                       (_NO_PRICES, on_no_prices_goodbye)]
        self._reported: set[int] = set()

    async def __call__(self, text: str, text_type: str) -> str:
        text = speak_phone_numbers(await spoken_text_transform(text, text_type))
        if self._rewrite is not None:
            text = self._rewrite(text)
        key = _norm(text)
        if key in _GOODBYE_SENTENCES:
            if key in self._said:
                logger.info(f"Dropped a repeat of a goodbye line: {text!r}")
                return ""
            self._said.add(key)
            for i, (sentences, callback) in enumerate(self._lines):
                if callback is not None and i not in self._reported and self._said >= sentences:
                    if callback() is False:
                        # Ignored (e.g. the closing line before the order was confirmed): it may be said, and
                        # reported, again later, instead of being swallowed as a repeat (review fix 2026-12-01).
                        self._said -= sentences
                    else:
                        self._reported.add(i)
        if text.strip() and self._on_spoken is not None:
            self._on_spoken(text)
        return text


async def spoken_text_transform(text: str, text_type: str) -> str:
    """A Pipecat text transform: drops a code-like sentence (an empty result is not spoken or recorded)."""
    if looks_like_code(text):
        logger.warning(f"Dropped code-like LLM text instead of speaking it: {text!r}")
        return ""
    return text
