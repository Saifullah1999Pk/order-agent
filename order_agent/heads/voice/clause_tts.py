"""Speak a sentence clause by clause, so the first audio comes sooner.

Why (measured 2026-12-03, Kokoro on this PC's CPU): Kokoro synthesises a short sentence in one piece, so the first
audio waits for the whole sentence. The address line's first audio took 4.1 s as one sentence and 0.7 s from its first
clause. A reply started about 4 s after the restaurant stopped, most of it this wait.

Only the synthesis is split: the speech filter (SpokenTextGuard), the goodbye-line detection and the transcript still
receive whole sentences from the LLM text processor upstream.
"""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator

from pipecat.frames.frames import Frame
from pipecat.services.kokoro.tts import KokoroTTSService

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


class ClauseKokoroTTSService(KokoroTTSService):
    """Kokoro TTS that speaks each sentence clause by clause (see the module docstring)."""

    async def _synthesise(self, text: str, context_id: str) -> AsyncGenerator[Frame, None]:
        async for frame in super().run_tts(text, context_id):
            yield frame

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame, None]:
        for piece in split_clauses(text):
            async for frame in self._synthesise(piece, context_id):
                yield frame
