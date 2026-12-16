"""Who picked up the staff phone (spec 012 T026): told from the first words, before the caller is left with them."""

import asyncio
from types import SimpleNamespace

import pytest
from loguru import logger


from livekit_web_fakes import FakeClock, settle
from order_agent.heads.livekit.phone.first_words import FirstWords, sounds_of


class Ear:
    """Scripted sounds: (secs, kind, text) on the fake clock."""

    def __init__(self, *script) -> None:
        self.clock = FakeClock()

        async def sounds():
            at = 0.0
            for secs, kind, text in script:
                await self.clock.sleep(secs - at)
                at = secs
                yield kind, text
            await asyncio.Event().wait()

        self.words = FirstWords(sounds(), clock=lambda: self.clock.now, sleep=self.clock.sleep)

    async def verdict(self) -> tuple[str, float]:
        found = asyncio.ensure_future(self.words.verdict())
        while not found.done():
            await self.clock.advance(0.1)
        await self.words.stop()
        return found.result(), self.clock.now


async def test_a_person_says_hello_and_waits():
    verdict, at = await Ear((1, "speaking", ""), (2, "silent", ""), (3, "words", "Front desk, hello?")).verdict()
    assert verdict == "answered" and 3 <= at < 3.3


async def test_nobody_speaks():
    verdict, at = await Ear().verdict()
    assert verdict == "no_answer" and 10 <= at < 10.3


async def test_noise_is_no_word():
    verdict, _ = await Ear((1, "speaking", ""), (2, "silent", "")).verdict()
    assert verdict == "no_answer"


async def test_a_first_word_at_the_last_moment_is_waited_for():
    verdict, _ = await Ear((9.5, "speaking", ""), (10.5, "silent", ""), (12, "words", "Hello?")).verdict()
    assert verdict == "answered"


async def test_a_recorded_greeting_in_two_parts():
    ear = Ear((1, "speaking", ""), (2.5, "silent", ""), (3, "speaking", ""), (3.5, "words", "You have reached Bundu Khan."),
              (5, "silent", ""), (6, "words", "Please leave a message after the tone."))
    assert (await ear.verdict())[0] == "voicemail" and ear.words.machine


async def test_a_machine_is_still_noticed_after_the_verdict():
    """The greeting may pause longer than a person would; the introduction is spoken by then, but the caller is still here."""
    ear = Ear((1, "speaking", ""), (2, "silent", ""), (2.5, "words", "You have reached Bundu Khan."),
              (5, "speaking", ""), (7, "silent", ""), (8, "words", "Please leave a message after the tone."))
    found = asyncio.ensure_future(ear.words.verdict())
    await ear.clock.advance(4)
    assert found.result() == "answered" and not ear.words.machine
    await ear.clock.advance(5)
    assert ear.words.machine
    await ear.words.stop()


async def test_somebody_who_never_stops_is_a_person_in_the_end():
    ear = Ear((1, "speaking", ""), (4, "silent", ""), (4.1, "speaking", ""), (5, "words", "Yes hello wait a second"))
    verdict, at = await ear.verdict()
    assert verdict == "answered" and at < 26


async def test_the_sound_goes_through_the_agents_own_recogniser(monkeypatch):
    """The real adapter over a scripted speech detector and recogniser, on frames of a fake track."""
    import numpy as np
    from livekit import rtc

    from livekit_audio_fakes import RATE, SlowWhisper, _VAD

    class FakeStream:
        @classmethod
        def from_track(cls, **_options):
            return cls()

        async def __aiter__(self):
            for level in [0] * 5 + [1000] * 30 + [0] * 30:
                await asyncio.sleep(0)
                yield SimpleNamespace(frame=rtc.AudioFrame(np.full(160, level, np.int16).tobytes(), RATE, 1, 160))

        async def aclose(self):
            pass

    monkeypatch.setattr(rtc, "AudioStream", FakeStream)
    publication = SimpleNamespace(track=object(), kind=rtc.TrackKind.KIND_AUDIO)
    phone = SimpleNamespace(track_publications={})
    models = SimpleNamespace(whisper=SlowWhisper(("Front desk, hello.", 0.0)), vad=_VAD())
    heard = []

    async def listen():
        async for sound in sounds_of(phone, models):
            heard.append(sound)

    listening = asyncio.ensure_future(listen())
    await asyncio.sleep(0.1)
    phone.track_publications["t"] = publication  # the track comes a moment after the phone
    async with asyncio.timeout(5):
        while len(heard) < 3:
            await asyncio.sleep(0.01)
    listening.cancel()
    await settle()
    assert heard == [("speaking", ""), ("silent", ""), ("words", "Front desk, hello.")]


async def test_a_recogniser_that_fails_is_not_silence():
    """Review M6: somebody picked up, and our own fault must not hang up on them."""
    clock, lines = FakeClock(), []

    async def breaks():
        await clock.sleep(1)
        raise RuntimeError("secret words")
        yield

    sink = logger.add(lines.append, level=0)
    try:
        words = FirstWords(breaks(), clock=lambda: clock.now, sleep=clock.sleep)
        found = asyncio.ensure_future(words.verdict())
        await clock.advance(2)
    finally:
        logger.remove(sink)
    assert found.result() == "answered" and not words.machine
    assert "RuntimeError" in "".join(lines) and "secret" not in "".join(lines)
    await words.stop()


@pytest.mark.parametrize("broken", ["sound", "recogniser"])
async def test_errors_of_the_sound_and_the_recogniser_come_out(monkeypatch, broken):
    import numpy as np
    from livekit import rtc

    from livekit_audio_fakes import RATE, _VAD
    from order_agent.heads.livekit import local_stt

    class FakeStream:
        @classmethod
        def from_track(cls, **_options):
            return cls()

        async def __aiter__(self):
            if broken == "sound":
                raise ValueError("no sound")
            for level in [1000] * 30 + [0] * 30:
                await asyncio.sleep(0)
                yield SimpleNamespace(frame=rtc.AudioFrame(np.full(160, level, np.int16).tobytes(), RATE, 1, 160))
            await asyncio.Event().wait()

        async def aclose(self):
            pass

    async def fails(*_args, **_options):
        raise ValueError("no model")

    monkeypatch.setattr(rtc, "AudioStream", FakeStream)
    monkeypatch.setattr(local_stt.WhisperSTT, "_recognize_impl", fails)
    phone = SimpleNamespace(track_publications={"t": SimpleNamespace(track=object(), kind=rtc.TrackKind.KIND_AUDIO)})
    with pytest.raises(Exception) as caught:
        async with asyncio.timeout(20):
            async for _sound in sounds_of(phone, SimpleNamespace(whisper=None, vad=_VAD())):
                pass
    assert not isinstance(caught.value, TimeoutError)  # an error, not our own time limit
