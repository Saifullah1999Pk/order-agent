"""LiveKit: no speech segment is dropped without a log line, and confident words are kept (live call 20261214-073703:
5.8 s of caller speech at 07:38:09 gave no transcript and no log line, and the caller waited 15 s)."""

from types import SimpleNamespace

import pytest
from loguru import logger

from order_agent.heads.livekit.local_stt import WhisperSTT
from order_agent.heads.shared.hearing import confident_speech
from test_livekit_local_stt import _heard


def seg(text, no_speech, logprob=None, start=0.0, end=2.0):
    return SimpleNamespace(text=text, no_speech_prob=no_speech, avg_logprob=logprob, start=start, end=end)


@pytest.fixture
def logged():
    lines = []
    sink = logger.add(lambda m: lines.append(m.record["message"]), level="INFO")
    yield lines
    logger.remove(sink)


@pytest.mark.parametrize("segment", [
    seg(" 45 minutes.", 0.31, -0.5),  # the clean synthetic line of the brief
    seg(" For 150 rupees.", 0.42, -0.49),  # measured on Saif's own recording 20261206-191908: dropped until now
    seg(" Sure, we can do that.", 0.45, -0.41),  # his recording 20261206-202226, quieter and with noise
    seg(" So, the total will be 1000 rupees.", 0.40, -0.78),  # 20261206-202320, the same
    seg(" The total is 1840 rupees.", 0.72, -0.35),
    seg(" Let me see.", 0.14, -1.02),  # under the threshold: kept as before, whatever the words' score
])
def test_confident_words_are_kept(segment, logged):
    assert confident_speech([segment]) == segment.text.strip()
    assert logged == []


@pytest.mark.parametrize("segment", [
    seg(" Tandoori roti", 0.61, -0.80),  # clicks only, as measured
    seg(" Thank you.", 0.87, -0.40), seg(" Mumbled.", 0.5, -1.2),
    seg(" Mumbled.", 0.5, None),  # no score: as before
])
def test_a_dropped_segment_is_logged_with_its_scores(segment, logged):
    assert confident_speech([segment]) == ""
    (line,) = logged
    assert segment.text.strip() in line and f"{segment.no_speech_prob:.2f}" in line and "2.0 s" in line
    assert segment.avg_logprob is None or f"{segment.avg_logprob:.2f}" in line


class Segments:
    def __init__(self, *segments):
        self.segments = segments

    def transcribe(self, _samples, **_kwargs):
        return iter(self.segments), None


async def test_the_livekit_head_keeps_the_callers_words_and_logs_the_rest(logged):
    stt = WhisperSTT(model=Segments(seg(" Sure, it will be 1840.", 0.45, -0.4), seg(" Uh.", 0.9, -0.9, 2.0, 2.5)))
    assert await _heard(stt) == "Sure, it will be 1840."
    assert len(logged) == 1 and "'Uh.'" in logged[0]


async def test_phantoms_and_hint_echoes_are_still_dropped(logged):
    hint = "Restaurant order: chicken biryani, raita, mutton karahi, garlic naan."
    for text in (" Thank you for watching!", " Restaurant order: chicken biryani, raita, mutton karahi."):
        assert await _heard(WhisperSTT(model=Segments(seg(text, 0.5, -0.5)), hint=hint)) == ""


async def test_speech_that_gave_no_words_at_all_is_logged(logged):
    assert await _heard(WhisperSTT(model=Segments())) == ""  # Whisper itself returned no segment
    (line,) = logged
    assert "no words" in line and "0.5 s" in line
