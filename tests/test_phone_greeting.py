"""The help line's greeting on a whole call with scripted sound (spec 012 reviews I1, M5): said at once, without Gemini."""

import asyncio

import numpy as np
import pytest
from livekit import rtc

from livekit_audio_fakes import RATE, SECS_PER_CHAR, VoiceCall
from livekit_fakes import FakeJob, text, written_reports
from order_agent.controller.job import Opening

GREETING = "Hello, you have reached Bundu Khan. How can I help you?"


class GreetingCall(VoiceCall):
    """The call's hooks with the greeting's sound made beforehand."""

    def __init__(self, tmp_path, **scripts) -> None:
        job = FakeJob()
        job.opening = Opening(0.0, "Say hello.", line=GREETING)
        super().__init__(job, tmp_path, live_hooks=True, **scripts)
        self.voice.texts.append(GREETING)
        samples = np.full(int(RATE * SECS_PER_CHAR * len(GREETING)), 1, np.int16)
        self.opening_sound = [rtc.AudioFrame(part.tobytes(), RATE, 1, len(part)) for part in np.split(samples, 11)]


@pytest.fixture(autouse=True)
def _reports(monkeypatch):
    written_reports(monkeypatch)


def _context(request) -> list[tuple[str, str]]:
    return [(i.role, i.text_content) for i in request[0].items if i.type == "message" and i.role != "system"]


async def test_it_is_said_at_once_and_the_llm_knows_it(tmp_path):
    call = GreetingCall(tmp_path, whisper=[("How much is the naan?", 0.0)], llm=[(0, [text("Sixty rupees.")])])
    async with call:
        call.call.channel_opened()
        await call.until(lambda: call.speaker.heard == [GREETING])
        assert call.llm.requests == []
        await call.caller.say(0.2)
        await call.until(lambda: len(call.speaker.heard) == 2)
        assert _context(call.llm.requests[0]) == [("assistant", GREETING), ("user", "How much is the naan?")]
        assert call.lines()[:2] == [("agent", GREETING), ("restaurant", "How much is the naan?")]


async def test_noise_does_not_stop_it(tmp_path):
    call = GreetingCall(tmp_path, whisper=[("", 0.0), ("", 0.0)])
    async with call:
        noise = asyncio.ensure_future(call.caller.say(0.15))  # as the phone is picked up
        await asyncio.sleep(0.08)
        call.call.channel_opened()
        await noise
        await call.until(lambda: call.speaker.started_at)
        await asyncio.sleep(0.1)
        await call.caller.say(0.15)  # and in the middle of it
        await call.until(lambda: call.speaker.heard)
        assert call.speaker.heard == [GREETING] and call.llm.requests == []


async def test_words_do_stop_it_and_are_answered(tmp_path):
    call = GreetingCall(tmp_path, whisper=[("How much is the naan?", 0.0)], llm=[(0, [text("Sixty rupees.")])])
    async with call:
        call.call.channel_opened()
        await call.until(lambda: call.speaker.started_at)
        await asyncio.sleep(0.1)
        await call.caller.say(0.3)
        await call.until(lambda: "Sixty rupees." in call.speaker.heard)
        assert GREETING not in call.speaker.heard
