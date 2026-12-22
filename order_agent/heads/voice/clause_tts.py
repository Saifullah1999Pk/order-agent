"""Speak a sentence clause by clause, so the first audio comes sooner.

Why (measured 2026-12-03, Kokoro on this PC's CPU): Kokoro synthesises a short sentence in one piece, so the first
audio waits for the whole sentence. The address line's first audio took 4.1 s as one sentence and 0.7 s from its first
clause. A reply started about 4 s after the restaurant stopped, most of it this wait.

Only the synthesis is split: the speech filter (SpokenTextGuard), the goodbye-line detection and the transcript still
receive whole sentences from the LLM text processor upstream.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

from pipecat.frames.frames import Frame
from pipecat.services.kokoro.tts import KokoroTTSService

from order_agent.heads.shared.clauses import _CLAUSE_END, _MIN_WORDS, split_clauses  # noqa: F401  moved there


class ClauseKokoroTTSService(KokoroTTSService):
    """Kokoro TTS that speaks each sentence clause by clause (see the module docstring)."""

    async def _synthesise(self, text: str, context_id: str) -> AsyncGenerator[Frame, None]:
        async for frame in super().run_tts(text, context_id):
            yield frame

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame, None]:
        for piece in split_clauses(text):
            async for frame in self._synthesise(piece, context_id):
                yield frame
