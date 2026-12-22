"""Holds a reply while the caller is still saying something the agent has not heard yet.

Whisper on this CPU takes 2 to 4 s per segment, so LiveKit often commits the caller's first line while their next one
is still being recognised ("transcript arrives after turn has been committed"). The reply to the first line then
started, or ran its tools, and was cut off by the second line's words (all five live calls of 2026-12-14). LiveKit has
no setting for this: ``min_delay`` is a fixed wait on every turn, and the words came up to 4.2 s later.

CallerSpeech knows whether something is pending: the caller is speaking, a segment is being recognised, or a spoken
segment still waits for its recognition (LiveKit recognises one at a time). ReplyHold is one reply's wait: nothing
pending, no wait; the new transcript is empty, the reply goes on; it has words, LiveKit discards the reply and answers
both lines, so the reply stays held until then. Both waits are bounded.
"""

from __future__ import annotations

import asyncio
import time

from loguru import logger

HOLD_SECS = 6.0  # the longest wait for a recognition; the time the caller is speaking does not count
SPEAKING_SECS = 30.0  # the longest wait for a caller who keeps speaking (or steady noise taken for speech)
# From when the caller is quiet and recognised: LiveKit discards the reply at once, or when it commits the new words
# (2.5 s at the latest).
DISCARD_SECS = 3.5
START_SECS = 0.5  # a segment's recognition starts within this time, or never


class CallerSpeech:
    """Fed by the recogniser (recognition_started/done) and by the session's caller state."""

    def __init__(self, *, start_secs: float = START_SECS) -> None:
        self.words = 0  # how many transcripts with words there have been
        self.speaking = False
        self._running = 0
        self._waiting = 0  # spoken segments whose recognition has not started; -1: it started before we were told
        self._waiting_since = 0.0
        self._start_secs = start_secs
        self._changed = asyncio.Event()

    def caller_state(self, state: str) -> None:
        speaking = state == "speaking"
        if speaking == self.speaking:
            return
        self.speaking = speaking
        if speaking:
            self._waiting = max(0, self._waiting)
        else:
            self._waiting += 1
            self._waiting_since = time.monotonic()
        self._notify()

    def recognition_started(self) -> None:
        self._running += 1
        self._waiting = max(-1, self._waiting - 1)
        self._notify()

    def recognition_done(self, text: str) -> None:
        self._running -= 1
        self._waiting_since = time.monotonic()
        if text:
            self.words += 1
        self._notify()

    @property
    def pending(self) -> bool:
        if self.speaking or self._running > 0:
            return True
        if self._waiting > 0 and time.monotonic() - self._waiting_since < self._start_secs:
            return True
        self._waiting = min(0, self._waiting)
        return False

    def _notify(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    async def changed(self, timeout: float) -> None:
        """Until something changed, or ``timeout`` (a waiting segment can also time out without an event)."""
        try:
            await asyncio.wait_for(self._changed.wait(), timeout)
        except asyncio.TimeoutError:
            pass


class ReplyHold:
    """One reply's wait, from the words known when it was started."""

    def __init__(self, speech: CallerSpeech, *, limit: float = HOLD_SECS, speaking_limit: float = SPEAKING_SECS,
                 discard_secs: float = DISCARD_SECS) -> None:
        self._speech = speech
        self._words = speech.words
        self._limits = {False: limit, True: speaking_limit}  # by whether the caller is speaking
        self._discard_secs = discard_secs
        self.released = False  # waited as long as it may: not held again
        self.held_secs = 0.0

    async def settled(self) -> None:
        """Returns when the reply may go on; at once when nothing is pending."""
        if self.released or not (self._speech.pending or self._speech.words != self._words):
            return
        started = time.monotonic()
        try:
            await self._wait()
        finally:  # also when LiveKit discards the reply (this wait is cancelled)
            held = time.monotonic() - started
            self.held_secs += held
            logger.info(f"Reply held {held:.2f}s: the caller's next words were still being recognised")

    async def _wait(self) -> None:
        words, quiet_since = self._speech.words, None
        left = dict(self._limits)
        while True:
            superseded = self._speech.words != self._words
            if self._speech.words != words:  # a new recognition gets its own time; speaking adds up
                words, left[False] = self._speech.words, self._limits[False]
            since = time.monotonic()
            if self._speech.pending:
                quiet_since, speaking = None, self._speech.speaking
                if left[speaking] <= 0:
                    logger.warning("The caller's next words are still not recognised; the reply goes on without them")
                    break
                await self._speech.changed(min(0.05, left[speaking]))
                left[speaking] -= time.monotonic() - since
                continue
            if not superseded:
                return
            # The caller is quiet and recognised: LiveKit discards this reply now, or when it commits the words.
            quiet_since = since if quiet_since is None else quiet_since
            remaining = quiet_since + self._discard_secs - since
            if remaining <= 0:
                break
            await self._speech.changed(remaining)
        self.released = True
