"""Save what the bot hears, to test speech recognisers on a real voice (2026-12-06).

Saif's third browser call: local Whisper base misheard his voice often ("No, there's no way that my worker and use
the tags right there" for a no-tax answer). The 20 benchmark lines are a clean synthetic voice, on which every model
gets the amounts right, so models can only be compared on recordings of a real caller. Off unless
ORDER_AGENT_SAVE_AUDIO names a folder; files stay on this PC (recordings/ is git-ignored).
"""

import asyncio
import wave

import pytest
from pipecat.frames.frames import TranscriptionFrame
from pipecat.services.whisper.stt import WhisperSTTService

from order_agent.config import Settings, load_settings
from order_agent.heads.voice.fast_stt import build_stt


@pytest.fixture
def no_model_load(monkeypatch):
    monkeypatch.setattr(WhisperSTTService, "_load", lambda self: None)


def test_off_by_default(no_model_load):
    assert Settings(google_api_key="g").save_audio is None
    assert type(build_stt(Settings(google_api_key="g"))) is WhisperSTTService


def test_the_setting_is_read_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("GOOGLE_API_KEY", "g")
    monkeypatch.setenv("ORDER_AGENT_SAVE_AUDIO", str(tmp_path))
    assert load_settings().save_audio == tmp_path


def test_each_segment_is_saved_as_a_wav_with_what_was_heard(no_model_load, tmp_path, monkeypatch):
    stt = build_stt(Settings(google_api_key="g", save_audio=tmp_path))

    async def fake_run_stt(self, audio):
        yield TranscriptionFrame("No tax.", "user", "2026-12-06T18:00:00")

    monkeypatch.setattr(WhisperSTTService, "run_stt", fake_run_stt)
    pcm = b"\x01\x00" * 16000  # one second of 16 kHz audio

    async def run():
        return [f async for f in stt.run_stt(pcm)]

    frames = asyncio.run(run())
    assert [f.text for f in frames] == ["No tax."]
    (wav,) = sorted(tmp_path.glob("*.wav"))
    with wave.open(str(wav)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()) == (16000, 1, 2, 16000)
    assert wav.with_suffix(".txt").read_text(encoding="utf-8") == "No tax."


def test_recordings_are_not_tracked_by_git():
    from pathlib import Path

    ignored = (Path(__file__).resolve().parent.parent / ".gitignore").read_text(encoding="utf-8").split()
    assert "recordings/" in ignored
