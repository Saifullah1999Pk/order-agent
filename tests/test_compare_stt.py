"""spec 013 T009: compare_stt.py with a fake gateway and a fake Whisper (no network, no model)."""

import asyncio
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from livekit.agents import stt

import compare_stt
from order_agent.evaltools.robot_phone.scripts import all_lines, voice_file

RATE = 16000


def _wav(path: Path, level: float, secs: float = 1.0, rate: int = RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.full(int(rate * secs), int(level * 32767), np.int16).tobytes())


def _level(samples) -> int:
    return int(round(float(np.abs(samples).max()) * 10))  # a clip's level 0.1, 0.2, ... says which clip it is


class Fakes:
    """Whisper and the gateway as functions of the clip's level; the gateway also counts its uses."""

    def __init__(self, whisper: dict, gateway: dict) -> None:
        self.whisper_says, self.gateway_says, self.gateway_uses = whisper, gateway, 0

    def whisper(self, samples) -> str:
        return self.whisper_says[_level(samples)]

    async def gateway(self, samples) -> str:
        self.gateway_uses += 1
        return self.gateway_says[_level(samples)]


@pytest.fixture
def root(tmp_path):
    """Two browser clips: 1 s each. Reference 1: dish and number. Reference 2: a number only."""
    _wav(tmp_path / "recordings" / "a.wav", 0.1)
    _wav(tmp_path / "recordings" / "b.wav", 0.2, secs=2.0)
    _wav(tmp_path / "recordings" / "unreferenced.wav", 0.3)  # no reference: left out
    ref = tmp_path / "recordings" / "reference"
    ref.mkdir()
    (ref / "a.txt").write_text("chicken tikka for 650", encoding="utf-8")
    (ref / "b.txt").write_text("the fee is 150", encoding="utf-8")
    return tmp_path


FAKES = dict(whisper={1: "chicken tikka for 650", 2: "the fee is 250"},
             gateway={1: "chicken tikka for 650", 2: "the fee is 150"})


def _run(root, *argv, fakes=None):
    fakes = fakes or Fakes(**FAKES)
    lines: list[str] = []
    code = compare_stt.main(["--root", str(root), *argv], whisper=fakes.whisper, gateway=fakes.gateway,
                            out=lines.append, today="2026-12-18")
    return code, "\n".join(lines), fakes


def test_without_yes_it_says_the_minutes_and_stops_before_the_gateway(root):
    code, out, fakes = _run(root, "--set", "browser")
    assert code == 2 and fakes.gateway_uses == 0
    assert "0.1 minutes" in out and "--yes" in out  # 4.0 s: 3 s of clips plus 0.5 s of silence after each
    assert not (root / "evals" / "results").exists()


def test_only_whisper_needs_no_yes_and_uses_no_gateway(root):
    code, out, fakes = _run(root, "--set", "browser", "--only", "whisper")
    assert code == 0 and fakes.gateway_uses == 0
    report = (root / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert "browser" in report and "whisper" in report and "deepgram" not in report.lower()
    # hand check: numbers 650 and 150 in the reference, Whisper heard 650 and 250: 1/2; dish: chicken tikka 1/1
    assert "| whisper | 2 | 1/2 | 1/1 |" in report


def test_both_recognisers_with_yes_score_list_disagreements_and_count_minutes(root):
    code, out, fakes = _run(root, "--set", "browser", "--yes")
    assert code == 0 and fakes.gateway_uses == 2
    report = (root / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert "| whisper | 2 | 1/2 | 1/1 |" in report
    assert "| deepgram | 2 | 2/2 | 1/1 |" in report
    assert "| 0.07 |" in report  # gateway minutes: 3.0 s of clips and 0.5 s of silence after each is 4.0 s
    # the clip where they differ on a number, with both texts and the reference
    assert "## Clips where the recognisers disagree" in report
    assert "b: reference 'the fee is 150'" in report and "whisper 'the fee is 250'" in report
    assert "deepgram 'the fee is 150'" in report
    assert "a: reference" not in report  # they agree on the other clip
    assert "browser" in out and "deepgram" in out  # a short summary is printed


def test_the_phone_set_is_the_same_clips_converted(root):
    code, out, fakes = _run(root, "--set", "phone", "--only", "whisper")
    report = (root / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert code == 0 and "## phone" in report and "| whisper | 2 | 1/2 | 1/1 |" in report


def test_the_robot_sets_read_the_lines_by_their_voice_files(tmp_path):
    line = all_lines()[1]  # "... one thousand four hundred and fifty rupees ..."
    _wav(voice_file(tmp_path / "voices", line), 0.1)
    fakes = Fakes(whisper={1: "tonight we only have the half chicken karahi at 1450 rupees"}, gateway={1: ""})
    code, out, _ = _run(tmp_path, "--set", "robot,robot-phone", "--only", "whisper", fakes=fakes)
    report = (tmp_path / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert code == 0 and "## robot\n" in report and "## robot-phone\n" in report
    assert "| whisper | 1 | 1/2 | 1/1 |" in report.split("## robot-phone")[0]  # 1450 found, "one dish" (1) not


def test_saved_calls_need_a_reference_next_to_them(tmp_path):
    _wav(tmp_path / "calls" / "20261217-123240.wav", 0.1)
    _wav(tmp_path / "calls" / "20261217-130000.wav", 0.2)
    (tmp_path / "calls" / "20261217-123240.reference.txt").write_text("chicken tikka for 650", encoding="utf-8")
    fakes = Fakes(whisper={1: "chicken tikka for 650"}, gateway={})
    code, out, _ = _run(tmp_path, "--set", "calls", "--calls", str(tmp_path / "calls"), "--only", "whisper", fakes=fakes)
    report = (tmp_path / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert code == 0 and "## calls" in report and "| whisper | 1 | 1/1 | 1/1 |" in report


def test_logs_alone_report_the_delays_per_recogniser(tmp_path):
    log = tmp_path / "call.log"
    log.write_text(
        "x - Transcription (deepgram): [Hi]\n"
        "x - Turn latency: 3.00s\n"
        "x - Turn latency part: EOU 0.40s, STT 0.60s, LLM TTFT 1.00s, TTS TTFB 0.30s\n"
        "x - Transcription (local): [Hi]\n"
        "x - Turn latency: 5.00s\n"
        "x - Turn latency part: EOU 0.40s, STT 2.60s, LLM TTFT 1.00s, TTS TTFB 0.30s\n", encoding="utf-8")
    code, out, fakes = _run(tmp_path, "--logs", str(log))
    assert code == 0 and fakes.gateway_uses == 0
    assert "deepgram | 1 | 0.60 s | 3.00 s" in out and "whisper | 1 | 2.60 s | 5.00 s" in out
    report = (tmp_path / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert "## Delays" in report and "deepgram | 1 | 0.60 s | 3.00 s" in report


def test_a_set_with_no_clips_says_so(tmp_path):
    code, out, _ = _run(tmp_path, "--set", "browser", "--only", "whisper")
    assert code == 0 and "no clips" in out.lower()


# --- streaming a file through the gateway STT


class _FakeStream:
    def __init__(self, texts):
        self.pushed, self.ended, self._texts = [], False, texts

    def push_frame(self, frame):
        self.pushed.append(frame)

    def end_input(self):
        self.ended = True

    async def aclose(self):
        pass

    def __aiter__(self):
        return self._events()

    async def _events(self):
        yield stt.SpeechEvent(type=stt.SpeechEventType.INTERIM_TRANSCRIPT, alternatives=[stt.SpeechData("en", "chi")])
        for text in self._texts:
            yield stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT, alternatives=[stt.SpeechData("en", text)])
        yield stt.SpeechEvent(type=stt.SpeechEventType.RECOGNITION_USAGE)


async def test_a_clip_is_streamed_in_20_ms_frames_and_the_finals_are_joined():
    stream = _FakeStream(["Chicken tikka,", "six fifty", ""])
    gateway = SimpleNamespace(stream=lambda: stream)
    samples = np.zeros(RATE, np.float32)  # 1 s
    text = await compare_stt.stream_through(gateway, samples)
    assert text == "Chicken tikka, six fifty"
    assert stream.ended and all(f.samples_per_channel == 320 and f.sample_rate == RATE for f in stream.pushed)
    assert len(stream.pushed) == 50 + 25  # the clip, then 0.5 s of silence for the gateway to finish the sentence


async def test_amounts_in_dollars_are_read_as_rupees():
    gateway = SimpleNamespace(stream=lambda: _FakeStream(["The fee is $1.50."]))
    assert compare_stt.heard_as_the_agent_reads(await compare_stt.stream_through(gateway, np.zeros(1600, np.float32))) \
        == "The fee is 150."
