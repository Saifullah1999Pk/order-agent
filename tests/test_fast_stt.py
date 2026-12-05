"""Speech to text: Groq first, local Whisper as a hedge (docs/superpowers/specs/2026-12-06-faster-replies-design.md).

Groq's hosted Whisper answered in 0.19 s against 0.58 s locally, with every amount right. Local Whisper starts only
when Groq is slow or fails, so a Groq problem costs at most the hedge delay, never the turn.
"""

import asyncio
from types import SimpleNamespace

import pytest
from pipecat.services.whisper.stt import WhisperSTTService

from order_agent.config import Settings, load_settings
from order_agent.heads.voice.fast_stt import HedgedWhisperSTTService, build_stt, first_transcript, speech_text, stt_hint

HEDGE = 0.05


def _after(secs: float, text: str | None = None, error: Exception | None = None, log: list | None = None, name: str = ""):
    async def run():
        if log is not None:
            log.append(name)
        await asyncio.sleep(secs)
        if error is not None:
            raise error
        return text

    return run


def _run(remote, local):
    return asyncio.run(first_transcript(remote, local, hedge_after=HEDGE))


def test_a_fast_remote_answer_is_used_and_local_never_starts():
    started = []
    text, source = _run(_after(0.01, "Biryani is 900.", log=started, name="remote"), _after(0.01, "local", log=started, name="local"))
    assert (text, source) == ("Biryani is 900.", "groq")
    assert started == ["remote"]


def test_a_failed_remote_falls_back_to_local_at_once():
    text, source = _run(_after(0.0, error=RuntimeError("503")), _after(0.01, "Biryani is 900."))
    assert (text, source) == ("Biryani is 900.", "local")


def test_a_slow_remote_is_hedged_and_the_quicker_local_answer_wins():
    text, source = _run(_after(1.0, "remote"), _after(0.01, "Biryani is 900."))
    assert (text, source) == ("Biryani is 900.", "local")


def test_a_slow_remote_still_wins_if_it_answers_before_local():
    text, source = _run(_after(HEDGE + 0.02, "Biryani is 900."), _after(1.0, "local"))
    assert (text, source) == ("Biryani is 900.", "groq")


def test_a_remote_failing_after_the_hedge_leaves_the_local_answer():
    text, source = _run(_after(HEDGE + 0.01, error=RuntimeError("timeout")), _after(0.1, "Biryani is 900."))
    assert (text, source) == ("Biryani is 900.", "local")


def test_silence_from_the_remote_is_an_answer_not_a_failure():
    started = []
    assert _run(_after(0.01, "", log=started, name="remote"), _after(0.01, "local", log=started, name="local")) == ("", "groq")
    assert started == ["remote"]


def test_both_failing_gives_no_text():
    assert _run(_after(0.0, error=RuntimeError("503")), _after(0.0, error=RuntimeError("no model"))) == ("", "none")


def test_segments_that_are_probably_not_speech_are_dropped_like_local_whisper():
    segments = [SimpleNamespace(text=" Biryani is 900.", no_speech_prob=0.01), {"text": " Thank you.", "no_speech_prob": 0.9}]
    assert speech_text(segments, 0.4) == "Biryani is 900."


def test_the_hint_names_the_brief_items_and_substitutes(brief):
    hint = stt_hint(brief)
    for line in brief.wanted:
        assert line.item in hint and all(s in hint for s in line.substitutes)
    assert "delivery fee" in hint and "Rs" in hint


@pytest.fixture
def no_model_load(monkeypatch):
    monkeypatch.setattr(WhisperSTTService, "_load", lambda self: None)


def test_with_a_groq_key_speech_goes_to_groq_first(brief, no_model_load):
    stt = build_stt(Settings(google_api_key="g", groq_api_key="k"), brief)
    assert isinstance(stt, HedgedWhisperSTTService) and stt._hint == stt_hint(brief)


def test_without_a_groq_key_or_with_local_chosen_only_local_whisper_runs(brief, no_model_load):
    assert type(build_stt(Settings(google_api_key="g"), brief)) is WhisperSTTService
    assert type(build_stt(Settings(google_api_key="g", groq_api_key="k", stt="local"), brief)) is WhisperSTTService


def test_the_stt_setting_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "g")
    monkeypatch.setenv("ORDER_AGENT_STT", "local")
    assert load_settings().stt == "local"
