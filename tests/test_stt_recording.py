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
from order_agent.heads.voice.fast_stt import LocalWhisperSTTService, build_stt


@pytest.fixture
def no_model_load(monkeypatch):
    monkeypatch.setattr(WhisperSTTService, "_load", lambda self: None)


def test_off_by_default(brief, no_model_load):
    assert Settings(google_api_key="g").save_audio is None
    assert type(build_stt(Settings(google_api_key="g"), brief)) is LocalWhisperSTTService


def test_the_setting_is_read_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("GOOGLE_API_KEY", "g")
    monkeypatch.setenv("ORDER_AGENT_SAVE_AUDIO", str(tmp_path))
    assert load_settings().save_audio == tmp_path


def test_each_segment_is_saved_as_a_wav_with_what_was_heard(brief, no_model_load, tmp_path, monkeypatch):
    stt = build_stt(Settings(google_api_key="g", save_audio=tmp_path), brief)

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


def test_the_bot_hears_with_whisper_small_by_default(brief, no_model_load):
    """Saif's recorded browser call (2026-12-06): base heard "2 tags" for "no tax", "the tutorial is" for "the total
    is" and lost a karahi/pulao line; small got them right (2.1 s a line against 0.7 s). medium and large-v3-turbo
    wrote rupee amounts as dollars ("$18.50" for 1850) and took 5-8 s."""
    assert Settings(google_api_key="g").whisper_model == "small"
    assert build_stt(Settings(google_api_key="g"), brief)._settings.model == "small"
    assert build_stt(Settings(google_api_key="g", whisper_model="base"), brief)._settings.model == "base"


def test_the_whisper_model_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "g")
    monkeypatch.setenv("ORDER_AGENT_WHISPER_MODEL", "base")
    assert load_settings().whisper_model == "base"
