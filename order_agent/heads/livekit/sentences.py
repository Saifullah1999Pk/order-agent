"""Text cut into sentences, as LiveKit's own (blingfire) sentence tokenizer cuts it."""

from __future__ import annotations

from livekit import blingfire


def sentences(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return []
    _, offsets = blingfire.text_to_sentences_with_offsets(text)
    return [s for s in (text[a:b].strip() for a, b in offsets) if s] or [text]


class SentenceCutter:
    """Cuts streamed text into sentences; the last, possibly unfinished, sentence is held until more text comes or
    the stream ends."""

    def __init__(self) -> None:
        self._buf = ""

    def push(self, text: str) -> list[str]:
        self._buf += text
        if not self._buf.strip():
            return []
        _, offsets = blingfire.text_to_sentences_with_offsets(self._buf)
        if len(offsets) < 2:
            return []
        last_start = offsets[-1][0]
        done = [self._buf[a:b].strip() for a, b in offsets[:-1]]
        self._buf = self._buf[last_start:]
        return [s for s in done if s]

    def flush(self) -> list[str]:
        rest, self._buf = self._buf, ""
        return sentences(rest)
