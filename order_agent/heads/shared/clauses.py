"""Split a sentence into clauses to synthesise in turn (first audio sooner). Pure text, no TTS engine."""

import re

_CLAUSE_END = re.compile(r"(?<=[,;:])\s+")
_MIN_WORDS = 3  # a middle piece shorter than this joins the next one, so the speech is not choppy


def split_clauses(text: str) -> list[str]:
    """Pieces of a sentence to synthesise in turn: split after , ; or :, with a short first piece (that is what makes
    the first audio quick) and middle pieces of at least _MIN_WORDS words."""
    parts = [p for p in _CLAUSE_END.split(text.strip()) if p]
    if len(parts) <= 1:
        return parts
    pieces = [parts[0]]
    pending = ""
    for part in parts[1:]:
        pending = f"{pending} {part}".strip()
        if len(pending.split()) >= _MIN_WORDS:
            pieces.append(pending)
            pending = ""
    if pending:
        if len(pieces) > 1:
            pieces[-1] = f"{pieces[-1]} {pending}"
        else:
            pieces.append(pending)
    return pieces
