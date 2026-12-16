"""What a phone that was picked up says first (spec 012 T026): a person, an answering machine, or nothing. The caller is
waiting, and must not be left alone with a machine or a dead line."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Literal

from livekit import rtc
from loguru import logger

from order_agent.heads.livekit.phone.results import ANSWERED, NO_ANSWER, VOICEMAIL
from order_agent.heads.livekit.phone.voicemail import VoicemailScreen

FIRST_WORDS_SECS = 10.0  # for the first word
PAUSE_SECS = 0.8  # this long after the last one it is our turn; a recorded greeting talks on
RECOGNISE_SECS = 4.0  # the recogniser's time for one line
LONGEST_SECS = 25.0  # somebody who never stops talking is a person, or a machine nobody has recognised
TICK_SECS = 0.05

Sound = tuple[Literal["speaking", "silent", "words"], str]


class FirstWords:
    """Listens from now on, until stop()."""

    def __init__(self, sounds: AsyncIterator[Sound], *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self._clock, self._sleep = clock, sleep
        self._screen = VoicemailScreen()
        self._speaking = False
        self._heard = False
        self._deaf = False  # the recogniser failed: nothing is known
        self._last = clock()  # when they last stopped
        self._recognising_until = 0.0
        self._listening = asyncio.ensure_future(self._listen(sounds))

    @property
    def machine(self) -> bool:
        return self._screen.found

    async def _listen(self, sounds: AsyncIterator[Sound]) -> None:
        try:
            await self._hear(sounds)
        except Exception as exc:  # ours, not theirs: somebody did pick up
            self._deaf = True
            logger.error(f"The staff phone could not be listened to ({type(exc).__name__}); going on with the handover")

    async def _hear(self, sounds: AsyncIterator[Sound]) -> None:
        async for kind, text in sounds:
            if kind == "speaking":
                self._speaking = True
            elif kind == "silent":
                self._speaking, self._last = False, self._clock()
                self._recognising_until = self._last + RECOGNISE_SECS
            else:
                self._recognising_until = 0.0
                self._heard = True
                self._screen.heard(text)

    async def verdict(self) -> str:
        """answered: a person is there and waits for us, or we cannot tell; no_answer: nobody said a word; voicemail."""
        start = self._clock()
        while (now := self._clock()) - start < LONGEST_SECS:
            busy = self._speaking or now < self._recognising_until
            if self.machine:
                return VOICEMAIL
            if self._deaf:
                return ANSWERED
            if not busy and self._heard and now - self._last >= PAUSE_SECS:
                return ANSWERED
            if not busy and not self._heard and now - start >= FIRST_WORDS_SECS:
                return NO_ANSWER
            await self._sleep(TICK_SECS)
        return ANSWERED if self._heard else NO_ANSWER

    async def stop(self) -> None:
        self._listening.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await self._listening


async def sounds_of(participant: Any, models: Any) -> AsyncIterator[Sound]:
    """A phone's sound through the agent's own speech detector and recogniser."""
    from livekit.agents import stt

    from order_agent.heads.livekit.local_stt import WhisperSTT

    while (track := _sound_track(participant)) is None:
        await asyncio.sleep(TICK_SECS)
    recogniser = stt.StreamAdapter(stt=WhisperSTT(model=models.whisper), vad=models.vad).stream()
    audio = rtc.AudioStream.from_track(track=track, sample_rate=16000, num_channels=1)

    async def feed() -> None:
        try:
            async for event in audio:
                recogniser.push_frame(event.frame)
        finally:
            recogniser.end_input()

    feeding = asyncio.ensure_future(feed())
    kinds = {stt.SpeechEventType.START_OF_SPEECH: "speaking", stt.SpeechEventType.END_OF_SPEECH: "silent",
             stt.SpeechEventType.FINAL_TRANSCRIPT: "words"}
    try:
        async for event in recogniser:
            if event.type in kinds:
                yield kinds[event.type], event.alternatives[0].text if event.alternatives else ""
        await feeding  # its error, if that is why nothing more comes
    finally:
        feeding.cancel()
        await recogniser.aclose()
        await audio.aclose()


def _sound_track(participant: Any) -> Any:
    return next((p.track for p in participant.track_publications.values()
                 if p.track is not None and p.kind == rtc.TrackKind.KIND_AUDIO), None)
