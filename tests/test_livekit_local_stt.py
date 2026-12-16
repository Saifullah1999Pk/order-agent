"""Local Whisper as a LiveKit STT (spec 011 T033, research R11), with a fake faster-whisper model."""

from types import SimpleNamespace

import numpy as np
import pytest
from livekit import rtc

from order_agent.heads.livekit import local_stt
from order_agent.heads.livekit.local_stt import WhisperSTT, load_whisper_model, whisper_for_job
from order_agent.jobs.restaurant_order.job import RestaurantOrderJob


class FakeWhisper:
    """faster-whisper's WhisperModel.transcribe shape: (segments, info); records each call's keyword arguments."""

    def __init__(self, *lines: str, no_speech_prob: float = 0.1) -> None:
        self.lines = lines
        self.no_speech_prob = no_speech_prob
        self.calls: list[dict] = []

    def transcribe(self, samples, **kwargs):
        self.calls.append({"samples": samples, **kwargs})
        return iter([SimpleNamespace(text=line, no_speech_prob=self.no_speech_prob) for line in self.lines]), None


def _frame(seconds: float = 0.5, rate: int = 16000) -> rtc.AudioFrame:
    samples = (np.sin(np.linspace(0, 440 * seconds, int(rate * seconds))) * 8000).astype(np.int16)
    return rtc.AudioFrame(data=samples.tobytes(), sample_rate=rate, num_channels=1, samples_per_channel=len(samples))


async def _heard(stt: WhisperSTT, frame=None) -> str:
    event = await stt.recognize(frame or _frame())
    return event.alternatives[0].text if event.alternatives else ""


def test_capabilities_non_streaming():
    stt = WhisperSTT(model=FakeWhisper())
    assert stt.capabilities.streaming is False
    assert stt.capabilities.interim_results is False


async def test_drops_hint_echo_and_whisper_phantom():
    hint = "Restaurant order: chicken biryani, raita, mutton karahi, garlic naan, mint lassi."
    stt = WhisperSTT(model=FakeWhisper(" Restaurant order: chicken biryani, raita, mutton karahi, garlic naan."), hint=hint)
    assert await _heard(stt) == ""  # only the hint coming back
    stt = WhisperSTT(model=FakeWhisper(" Thank you for watching, please subscribe to my channel."), hint=hint)
    assert await _heard(stt) == ""  # a silence phantom
    stt = WhisperSTT(model=FakeWhisper(" Chicken biryani is 900 rupees."), hint=hint)
    assert await _heard(stt) == "Chicken biryani is 900 rupees."
    stt = WhisperSTT(model=FakeWhisper(" Mumbled.", no_speech_prob=0.9), hint=hint)
    assert await _heard(stt) == ""  # probably not speech, as local Whisper keeps segments


async def test_uses_job_stt_hint_as_prompt(brief):
    job = RestaurantOrderJob(brief, menu_names=["Chicken Biryani", "Raita"])
    model = FakeWhisper(" Yes, we have biryani.")
    stt = whisper_for_job(job, model)
    assert await _heard(stt, _frame(rate=48000)) == "Yes, we have biryani."
    (kwargs,) = model.calls
    assert kwargs["initial_prompt"] == job.stt_hint()
    assert kwargs["language"] == "en"
    assert kwargs["samples"].dtype == np.float32 and len(kwargs["samples"]) == 8000  # 0.5 s at 16 kHz, mono


def test_model_loaded_once_per_process(monkeypatch):
    monkeypatch.setattr(local_stt, "_MODELS", {})
    built = []

    def factory(name, **kwargs):
        built.append((name, kwargs))
        return FakeWhisper()

    first = load_whisper_model("small", factory=factory)
    second = load_whisper_model("small", factory=factory)
    assert first is second
    assert built == [("small", {"device": "cpu", "compute_type": "int8"})]
