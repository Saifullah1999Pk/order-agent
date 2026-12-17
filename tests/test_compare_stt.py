"""spec 013 T009: compare_stt.py with a fake gateway and a fake Whisper (no network, no model)."""

import asyncio
import contextlib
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

    def __init__(self, whisper: dict, gateway: dict, gateway_fails: dict | None = None, whisper_fails: set | None = None) -> None:
        self.whisper_says, self.gateway_says, self.gateway_uses = whisper, gateway, 0
        self.gateway_fails, self.whisper_fails = gateway_fails or {}, whisper_fails or set()

    def whisper(self, samples) -> str:
        if _level(samples) in self.whisper_fails:
            raise RuntimeError("whisper broke")
        return self.whisper_says[_level(samples)]

    async def _hear(self, samples) -> str:
        self.gateway_uses += 1
        if _level(samples) in self.gateway_fails:
            raise self.gateway_fails[_level(samples)]
        return self.gateway_says[_level(samples)]

    def open_gateway(self):
        @contextlib.asynccontextmanager
        async def opened():
            yield self._hear

        return opened()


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
    code = compare_stt.main(["--root", str(root), *argv], whisper=fakes.whisper, gateway=fakes.open_gateway,
                            out=lines.append, today="2026-12-18")
    return code, "\n".join(lines), fakes


def test_without_yes_it_says_the_minutes_and_stops_before_the_gateway(root):
    code, out, fakes = _run(root, "--set", "browser")
    assert code == 2 and fakes.gateway_uses == 0
    assert "0.1 minutes" in out and "--yes" in out  # 6.0 s: 3 s of clips plus 1.5 s per clip of silence and margin
    assert not (root / "evals" / "results").exists()


def test_only_whisper_needs_no_yes_and_uses_no_gateway(root):
    code, out, fakes = _run(root, "--set", "browser", "--only", "whisper")
    assert code == 0 and fakes.gateway_uses == 0
    report = (root / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert "browser" in report and "whisper" in report and "| deepgram |" not in report
    # hand check: numbers 650 and 150 in the reference, Whisper heard 650 and 250: 1/2; dish: chicken tikka 1/1
    assert "| whisper | 2 | 1/2 | 1/2 | 1/1 |" in report


def test_both_recognisers_with_yes_score_list_disagreements_and_count_minutes(root):
    code, out, fakes = _run(root, "--set", "browser", "--yes")
    assert code == 0 and fakes.gateway_uses == 2
    report = (root / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert "| whisper | 2 | 1/2 | 1/2 | 1/1 |" in report
    assert "| deepgram | 2 | 2/2 | 2/2 | 1/1 |" in report
    assert "| 0.10 |" in report  # gateway minutes: 3.0 s of clips, 0.5 s of silence and 1 s of billing margin each is 6.0 s
    # the clip where they differ on a number, with both texts and the reference
    assert "## Clips to check by ear" in report
    assert "browser b (number or dish name differs): reference 'the fee is 150'" in report
    assert "whisper 'the fee is 250'" in report
    assert "deepgram 'the fee is 150'" in report
    assert "- browser a " not in report  # they agree on the other clip
    assert "browser" in out and "deepgram" in out  # a short summary is printed


def test_the_phone_set_is_the_same_clips_converted(root):
    code, out, fakes = _run(root, "--set", "phone", "--only", "whisper")
    report = (root / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert code == 0 and "## phone" in report and "| whisper | 2 | 1/2 | 1/2 | 1/1 |" in report


def test_the_robot_sets_read_the_lines_by_their_voice_files(tmp_path):
    line = all_lines()[1]  # "... one thousand four hundred and fifty rupees ..."
    _wav(voice_file(tmp_path / "voices", line), 0.1)
    fakes = Fakes(whisper={1: "tonight we only have the half chicken karahi at 1450 rupees"}, gateway={1: ""})
    code, out, _ = _run(tmp_path, "--set", "robot,robot-phone", "--only", "whisper", fakes=fakes)
    report = (tmp_path / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert code == 0 and "## robot\n" in report and "## robot-phone\n" in report
    assert "| whisper | 1 | 1/2 | 1/2 | 1/1 |" in report.split("## robot-phone")[0]  # 1450 found, "one dish" (1) not


def test_saved_calls_need_a_reference_next_to_them(tmp_path):
    _wav(tmp_path / "calls" / "20261217-123240.wav", 0.1)
    _wav(tmp_path / "calls" / "20261217-130000.wav", 0.2)
    (tmp_path / "calls" / "20261217-123240.reference.txt").write_text("chicken tikka for 650", encoding="utf-8")
    fakes = Fakes(whisper={1: "chicken tikka for 650"}, gateway={})
    code, out, _ = _run(tmp_path, "--set", "calls", "--calls", str(tmp_path / "calls"), "--only", "whisper", fakes=fakes)
    report = (tmp_path / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert code == 0 and "## calls" in report and "| whisper | 1 | 1/1 | 1/1 | 1/1 |" in report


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


# --- review I2: what Saif is asked to check, and what the report says about the references


def _lines_to_check(report: str) -> list[str]:
    part = report.split("## Clips to check by ear")[1].split("\n## ")[0]
    return [line for line in part.splitlines() if line.startswith("- ")]


def test_the_check_list_has_unsure_clips_and_any_word_difference_numbers_and_dishes_first(root):
    _wav(root / "recordings" / "20261206-191849-002.wav", 0.3)
    _wav(root / "recordings" / "20261206-191957-010.wav", 0.4)
    _wav(root / "recordings" / "20261206-192015-013.wav", 0.5)
    ref = root / "recordings" / "reference"
    for name, text in (("20261206-191849-002", "no minimum order"), ("20261206-191957-010", "see you soon"),
                       ("20261206-192015-013", "it is 40 minutes")):
        (ref / f"{name}.txt").write_text(text, encoding="utf-8")
    (ref / "UNSURE.md").write_text("Drafts to confirm: 191849-002 (wording), 192015-013 (40-40)", encoding="utf-8")
    fakes = Fakes(whisper={1: "chicken tikka for 650", 2: "the fee is 250", 3: "no minimum order",
                           4: "see you soon", 5: "it is 40 minutes"},
                  gateway={1: "chicken tikka for 650", 2: "the fee is 150", 3: "no minimum order",
                           4: "see you shortly", 5: "it is 40 minutes"})
    code, out, _ = _run(root, "--set", "browser", "--yes", fakes=fakes)
    report = (root / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    lines = _lines_to_check(report)
    assert [line.split(":")[0] for line in lines] == [
        "- browser b (number or dish name differs)",  # first: a number the two heard differently
        "- browser 20261206-191849-002 (reference not confirmed)",  # then the references Saif is unsure of
        "- browser 20261206-192015-013 (reference not confirmed)",
        "- browser 20261206-191957-010 (wording differs)"]  # then any other word
    assert "chicken tikka" not in " ".join(lines)  # agreement on a confirmed reference: not listed


def test_the_report_says_the_references_are_drafts_from_whispers_text_and_names_the_model(root):
    _run(root, "--set", "browser", "--only", "whisper")
    report = (root / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert "drafted from Whisper's own transcripts" in report and "final only after" in report
    assert "Whisper model: small" in report


def test_a_set_of_silent_clips_shows_no_error_rate(tmp_path):
    _wav(tmp_path / "recordings" / "quiet.wav", 0.1)
    (tmp_path / "recordings" / "reference").mkdir()
    (tmp_path / "recordings" / "reference" / "quiet.txt").write_text("", encoding="utf-8")
    fakes = Fakes(whisper={1: "hello there"}, gateway={})
    code, out, _ = _run(tmp_path, "--set", "browser", "--only", "whisper", fakes=fakes)
    report = (tmp_path / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert "n/a (2 words heard)" in report


# --- review C1: the real gateway path runs inside LiveKit's http context, in one event loop


async def test_the_real_gateway_stt_finds_its_http_session_and_serves_every_clip_in_one_loop(monkeypatch):
    """Without an open http context LiveKit's gateway STT raises "Attempted to use an http session outside of a job
    context" before any connection. Here the connection itself is the marker: nothing reaches the network."""
    import aiohttp

    from order_agent.config import Settings

    class Reached(Exception):
        pass

    sessions = []

    def ws_connect(self, *args, **kwargs):
        sessions.append(self)
        raise Reached()

    monkeypatch.setattr(aiohttp.ClientSession, "ws_connect", ws_connect)
    settings = Settings(livekit_url="wss://x.livekit.cloud", livekit_api_key="key", livekit_api_secret="s" * 32)
    async with compare_stt.real_gateway(settings, "Restaurant order: naan.")() as hear:
        for _ in range(2):  # two clips: the same session, the same loop
            with pytest.raises(Exception) as caught:
                await hear(np.zeros(3200, np.float32))
            assert "outside of a job context" not in str(caught.value)
    assert len(sessions) >= 2 and sessions[0] is sessions[1]


# --- strict numbers, failed clips, the summary line (live-run readiness)


@pytest.mark.parametrize("reference,heard,row", [
    # "one fifty" reads as 150 and as 1 for the lenient column; strict uses its one reading up
    ("it is 150 and 1", "it is one fifty", "| whisper | 1 | 2/2 | 1/2 | 0/0 |"),
    # a price said twice in words: the lenient reading of the whole sentence misses it, strict has two runs
    ("650 and 650", "six fifty and six fifty", "| whisper | 1 | 0/2 | 2/2 | 0/0 |"),
])
def test_strict_numbers_use_up_one_reading_per_spoken_run(tmp_path, reference, heard, row):
    _wav(tmp_path / "recordings" / "a.wav", 0.1)
    (tmp_path / "recordings" / "reference").mkdir()
    (tmp_path / "recordings" / "reference" / "a.txt").write_text(reference, encoding="utf-8")
    _run(tmp_path, "--set", "browser", "--only", "whisper", fakes=Fakes(whisper={1: heard}, gateway={}))
    report = (tmp_path / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert "| recogniser | clips | numbers right | numbers right (strict) |" in report
    assert row in report


def test_strict_reading_one_per_run():
    from order_agent.evaltools import stt_compare as sc

    assert sc.numbers_right_strict(["150", "1"], "one fifty") == (1, 2)
    assert sc.numbers_right_strict(["650", "650"], "six fifty and six fifty") == (2, 2)
    assert sc.numbers_right_strict(["1450"], "fourteen fifty") == (1, 1)
    assert sc.numbers_right_strict(["150"], "one hundred and fifty rupees") == (1, 1)
    assert sc.numbers_right_strict(["2500"], "2.5k") == (1, 1)
    assert sc.numbers_right_strict(["150", "150"], "150 and 150") == (2, 2)
    assert sc.numbers_right_strict(["150", "150"], "150") == (1, 2)
    assert sc.numbers_right_strict(["150"], "one forty") == (0, 1)


def test_a_failed_clip_is_listed_skipped_and_the_run_goes_on(root):
    fakes = Fakes(**FAKES, gateway_fails={2: asyncio.TimeoutError()})
    code, out, _ = _run(root, "--set", "browser", "--yes", fakes=fakes)
    report = (root / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert code == 0 and fakes.gateway_uses == 2
    assert "## Failed clips" in report and "- browser b (deepgram): TimeoutError" in report
    assert "| whisper | 1 | 1/1 | 1/1 | 1/1 |" in report and "| deepgram | 1 | 1/1 | 1/1 | 1/1 |" in report  # b left out of both
    assert "b (deepgram)" in out or "failed" in out.lower()


def test_three_failures_in_a_row_stop_the_gateway_and_the_report_is_still_written(tmp_path):
    for i, level in enumerate((0.1, 0.2, 0.3, 0.4), 1):
        _wav(tmp_path / "recordings" / f"c{i}.wav", level)
    ref = tmp_path / "recordings" / "reference"
    ref.mkdir()
    for i in range(1, 5):
        (ref / f"c{i}.txt").write_text("hello", encoding="utf-8")
    boom = RuntimeError("credit used up")
    fakes = Fakes(whisper={n: "hello" for n in (1, 2, 3, 4)}, gateway={},
                  gateway_fails={1: boom, 2: boom, 3: boom, 4: boom})
    code, out, _ = _run(tmp_path, "--set", "browser", "--yes", fakes=fakes)
    report = (tmp_path / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert code == 0 and fakes.gateway_uses == 3
    assert report.count("RuntimeError: credit used up") == 3 and "not tried" in report


def test_a_gateway_that_cannot_open_gives_a_report_with_every_clip_failed(root):
    @contextlib.asynccontextmanager
    async def broken():
        raise RuntimeError("no http context")
        yield

    fakes = Fakes(**FAKES)
    lines = []
    code = compare_stt.main(["--root", str(root), "--set", "browser", "--yes"], whisper=fakes.whisper, gateway=broken,
                            out=lines.append, today="2026-12-18")
    report = (root / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert code == 0 and "## Failed clips" in report and report.count("RuntimeError: no http context") == 2


def test_a_whisper_failure_skips_the_clip_too(root):
    fakes = Fakes(**FAKES, whisper_fails={1})
    code, out, _ = _run(root, "--set", "browser", "--only", "whisper", fakes=fakes)
    report = (root / "evals" / "results" / "stt-2026-12-18.md").read_text(encoding="utf-8")
    assert code == 0 and "- browser a (whisper): RuntimeError: whisper broke" in report
    assert "| whisper | 1 |" in report


def test_the_summary_line_counts_each_kind_of_clip_to_check(root):
    fakes = Fakes(whisper={1: "chicken tikka for 650", 2: "the fee is 250"},
                  gateway={1: "chicken tikka for 650 please", 2: "the fee is 150"})
    code, out, _ = _run(root, "--set", "browser", "--yes", fakes=fakes)
    assert "2 clips to check by ear (1 numbers or dish names, 0 unsure references, 1 wording)" in out
