"""spec 013 T006 (FR-006): the caller's audio for a whole call as one 16 kHz mono WAV, and a .txt of the final
transcripts (time, recogniser, text). Off unless ORDER_AGENT_SAVE_AUDIO names a folder."""

import wave
from datetime import datetime

import numpy as np
from livekit import rtc

from livekit_audio_fakes import FakeGateway, VoiceCall
from livekit_fakes import NOW, FakeJob, written_reports
from order_agent.config import Settings
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.agent import build_agent
from order_agent.heads.livekit.call_recording import CallRecording


def _frame(rate=16000, channels=1, secs=0.5, level=1000):
    n = int(rate * secs)
    data = np.full(n * channels, level, np.int16)
    return rtc.AudioFrame(data=data.tobytes(), sample_rate=rate, num_channels=channels, samples_per_channel=n)


def test_the_wav_is_16k_mono_whatever_the_line_sends(tmp_path):
    rec = CallRecording(tmp_path / "saved", "20261217-123240")
    for _ in range(4):
        rec.push(_frame(rate=48000, channels=2, secs=0.25))  # a phone line or browser: 48 kHz, two channels
    rec.push(_frame(rate=16000, secs=1.0))
    rec.close()
    with wave.open(str(tmp_path / "saved" / "20261217-123240.wav")) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        assert abs(w.getnframes() / 16000 - 2.0) < 0.05  # 1 s + 1 s
        assert abs(int(np.frombuffer(w.readframes(1000), np.int16)[500]) - 1000) < 50


def test_the_text_lists_time_recogniser_and_text(tmp_path):
    rec = CallRecording(tmp_path, "call")
    rec.push(_frame(secs=2.0))
    rec.note("deepgram", "Chicken tikka, 650.")
    rec.push(_frame(secs=1.5))
    rec.note("whisper", "Yes.")
    rec.close()
    assert (tmp_path / "call.txt").read_text(encoding="utf-8").splitlines() == [
        "   2.0 s\tdeepgram\tChicken tikka, 650.", "   3.5 s\twhisper\tYes."]


def test_nothing_is_written_for_a_call_that_heard_nothing(tmp_path):
    rec = CallRecording(tmp_path / "saved", "call")
    rec.close()
    assert not (tmp_path / "saved").exists()


def test_off_by_default(tmp_path):
    call = CallSession(FakeJob(), reports_dir=tmp_path, now=NOW)
    assert build_agent(call, Settings())._recording is None


def test_on_with_a_folder_named_by_the_call_start(tmp_path):
    call = CallSession(FakeJob(), reports_dir=tmp_path, now=datetime(2026, 12, 17, 12, 32, 40))
    agent = build_agent(call, Settings(save_audio=tmp_path / "audio"))
    assert agent._recording.stem == "20261217-123240"


async def test_a_local_call_is_saved_too(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    rec = CallRecording(tmp_path, "local")
    async with VoiceCall(FakeJob(), tmp_path, whisper=[("The fee is 150.", 0.0)], llm=[(0.0, [])], recording=rec) as c:
        await c.caller.say(0.2)
        await c.until(lambda: ("restaurant", "The fee is 150.") in c.lines())
    rec.close()
    with wave.open(str(tmp_path / "local.wav")) as w:
        assert (w.getframerate(), w.getnchannels()) == (16000, 1) and w.getnframes() > 16000 * 0.2
    (line,) = (tmp_path / "local.txt").read_text(encoding="utf-8").splitlines()
    assert line.endswith("\twhisper\tThe fee is 150.")


async def test_a_deepgram_call_notes_which_recogniser_heard_each_line(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    rec = CallRecording(tmp_path, "dg")
    async with VoiceCall(FakeJob(), tmp_path, gateway=FakeGateway(), llm=[(0.0, [])], recording=rec) as c:
        await c.until(lambda: c.gateway.streams)
        await c.caller.say(0.2)
        c.gateway.final("The fee is $1.50.")
        await c.until(lambda: ("restaurant", "The fee is 150.") in c.lines())
    rec.close()
    (line,) = (tmp_path / "dg.txt").read_text(encoding="utf-8").splitlines()
    assert line.endswith("\tdeepgram\tThe fee is 150.")
