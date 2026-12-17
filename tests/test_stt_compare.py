"""spec 013 T008: the comparison's logic, on small cases checked by hand."""

import numpy as np
import pytest

from order_agent.evaltools import stt_compare as sc


# --- phone quality


def _tone(hz, secs=0.5, rate=16000, amp=8000):
    t = np.arange(int(rate * secs)) / rate
    return (amp / 32768 * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def _rms(x):
    return float(np.sqrt(np.mean(np.square(x[200:-200]))))


def test_mulaw_known_values():
    assert sc.mulaw_encode(np.array([0], np.int16))[0] == 0xFF
    assert sc.mulaw_decode(np.array([0xFF], np.uint8))[0] == 0
    assert sc.mulaw_decode(np.array([0x80], np.uint8))[0] == 32124  # the largest positive value
    assert sc.mulaw_decode(np.array([0x00], np.uint8))[0] == -32124
    assert sc.mulaw_encode(np.array([32767], np.int16))[0] == 0x80


def test_mulaw_round_trip_error_is_small_and_relative():
    x = np.array([-20000, -3000, -300, -30, 0, 30, 300, 3000, 20000], np.int16)
    back = sc.mulaw_decode(sc.mulaw_encode(x)).astype(int)
    assert all(abs(b - v) <= max(8, abs(v) * 0.04) for b, v in zip(back, x.astype(int)))


def test_phone_quality_keeps_length_and_the_voice_band():
    x = _tone(1000)
    y = sc.phone_quality(x)
    assert y.shape == x.shape and y.dtype == np.float32
    assert 0.85 < _rms(y) / _rms(x) < 1.15  # 1 kHz is in the phone band
    assert _rms(sc.phone_quality(_tone(6000))) < 0.05 * _rms(_tone(6000))  # 6 kHz is not (8 kHz sampling)


def test_phone_quality_of_silence_is_silence():
    assert float(np.abs(sc.phone_quality(np.zeros(1600, np.float32))).max()) == 0.0


def test_resample_changes_the_rate_and_drops_what_would_fold_back():
    down = sc.resample(_tone(1000, rate=24000), 24000, 16000)
    assert abs(len(down) - 8000) <= 1 and 0.9 < _rms(down) / _rms(_tone(1000)) < 1.1
    assert _rms(sc.resample(_tone(11000, rate=24000), 24000, 16000)) < 0.1 * _rms(_tone(1000))  # above the new 8 kHz limit
    assert sc.resample(_tone(1000), 16000, 16000).shape == (8000,)


# --- text normalising


@pytest.mark.parametrize("text,tokens", [
    ("Chicken Karahi, please.", ["chicken", "karahi", "please"]),
    ("That is 1,450 rupees.", ["that", "is", "1450"]),
    ("Rs. 650", ["650"]),
    ("one thousand four hundred fifty rupees", ["1450"]),
    ("six hundred and fifty", ["650"]),
    ("twenty five", ["25"]),
    ("sixty-five", ["65"]),
    ("one hundred five", ["105"]),
    ("two thousand", ["2000"]),
    ("eleven", ["11"]),
    ("six fifty", ["6", "50"]),  # not read as 650: two numbers
    ("forty forty minutes", ["40", "40", "minutes"]),
    ("I want one karahi and two naan", ["i", "want", "1", "karahi", "and", "2", "naan"]),
    ("It's 40 minutes", ["it's", "40", "minutes"]),
])
def test_normalise(text, tokens):
    assert sc.normalise(text) == tokens


def test_normalise_empty():
    assert sc.normalise("") == [] and sc.normalise("  .  ") == []


# --- scores


def test_numbers_right_counts_each_number_in_the_reference():
    ref = sc.normalise("two karahi at 1,450 and one naan at 150")
    assert sc.numbers_right(ref, sc.normalise("2 karahi at 1450 and 1 naan at 150")) == (4, 4)
    assert sc.numbers_right(ref, sc.normalise("two karahi at 1450 and one naan at 250")) == (3, 4)  # 150 heard as 250
    assert sc.numbers_right(ref, sc.normalise("nothing")) == (0, 4)
    assert sc.numbers_right(sc.normalise("no numbers here"), sc.normalise("anything 5")) == (0, 0)


def test_a_number_must_be_heard_as_often_as_it_was_said():
    ref = sc.normalise("150 and 150")
    assert sc.numbers_right(ref, sc.normalise("150")) == (1, 2)


NAMES = ["Chicken Karahi (Half)", "Chicken Karahi (Full)", "Seekh Kabab", "Naan"]


def test_menu_names_drop_sizes_and_repeats():
    assert sc.menu_phrases(NAMES) == [["chicken", "karahi"], ["seekh", "kabab"], ["naan"]]


def test_dish_names_right():
    phrases = sc.menu_phrases(NAMES)
    ref = sc.normalise("chicken karahi, two seekh kabab and naan")
    assert sc.dish_names_right(ref, sc.normalise("Chicken karahi, 2 seekh kabab and naan."), phrases) == (3, 3)
    assert sc.dish_names_right(ref, sc.normalise("chicken kari, 2 seek kebab and naan"), phrases) == (1, 3)
    assert sc.dish_names_right(sc.normalise("how are you"), sc.normalise("how are you"), phrases) == (0, 0)


def test_a_dish_said_twice_must_be_heard_twice():
    phrases = sc.menu_phrases(NAMES)
    ref = sc.normalise("naan, and another naan")
    assert sc.dish_names_right(ref, sc.normalise("naan and another one"), phrases) == (1, 2)


def test_word_errors():
    ref = sc.normalise("the delivery fee is 150")
    assert sc.word_errors(ref, ref) == (0, 5)
    assert sc.word_errors(ref, sc.normalise("the delivery fee is 250")) == (1, 5)  # one substitution
    assert sc.word_errors(ref, sc.normalise("delivery fee is 150")) == (1, 5)  # one deletion
    assert sc.word_errors(ref, sc.normalise("the very delivery fee is 150")) == (1, 5)  # one insertion
    assert sc.word_errors([], sc.normalise("noise")) == (1, 0)  # something heard in silence
    assert sc.word_errors([], []) == (0, 0)
    assert sc.word_errors(ref, []) == (5, 5)


def test_a_clip_score_and_totals():
    ref = "two karahi at 1,450"
    a = sc.score_clip("a", ref, "2 karahi at 1450", sc.menu_phrases(NAMES), secs=2.0)
    assert (a.numbers, a.dishes, a.errors, a.ref_words) == ((2, 2), (0, 0), 0, 4)
    b = sc.score_clip("b", "seekh kabab for 150", "seek kebab for 250", sc.menu_phrases(NAMES), secs=3.0)
    assert (b.numbers, b.dishes, b.errors, b.ref_words) == ((0, 1), (0, 1), 3, 4)
    total = sc.total([a, b])
    assert total.clips == 2 and total.numbers == (2, 3) and total.dishes == (0, 1)
    assert total.wer == pytest.approx(3 / 8) and total.secs == 5.0
    assert sc.total([]).wer == 0.0


def test_disagreements_are_clips_where_numbers_or_dishes_differ():
    names = sc.menu_phrases(NAMES)
    ref = "seekh kabab for 150"
    same = sc.score_clip("c1", ref, "seekh kabab for 150", names, secs=1)
    other = sc.score_clip("c1", ref, "seekh kabab for 150 rupees", names, secs=1)  # a different text, same scores
    assert not sc.disagree(same, other)
    worse = sc.score_clip("c1", ref, "seek kabab for 250", names, secs=1)
    assert sc.disagree(same, worse)


# --- delays from call logs

LOG = """\
2026-12-17 12:00:01.000 | DEBUG    | order_agent.heads.livekit.local_stt:_heard:103 - Transcription (local): [Hello.]
2026-12-17 12:00:03.000 | INFO     | order_agent.heads.livekit.latency:_on_item:60 - Turn latency: 5.00s
2026-12-17 12:00:03.001 | INFO     | order_agent.heads.livekit.latency:_on_item:61 - Turn latency part: EOU 0.50s, STT 2.40s, LLM TTFT 1.00s, TTS TTFB 0.30s
2026-12-17 12:00:09.000 | DEBUG    | order_agent.heads.livekit.stt_chain:heard:99 - Transcription (deepgram): [Hello again.]
2026-12-17 12:00:10.000 | INFO     | x:y:1 - Turn latency: 3.00s
2026-12-17 12:00:10.001 | INFO     | x:y:2 - Turn latency part: EOU 0.40s, STT 0.60s, LLM TTFT n/a, TTS TTFB 0.30s
2026-12-17 12:00:19.000 | DEBUG    | order_agent.heads.livekit.stt_chain:heard:99 - Transcription (deepgram): [Third.]
2026-12-17 12:00:20.000 | INFO     | x:y:1 - Turn latency: 4.00s
2026-12-17 12:00:20.001 | INFO     | x:y:2 - Turn latency part: EOU 0.40s, STT 0.80s, LLM TTFT 1.0s, TTS TTFB 0.30s
2026-12-17 12:00:29.000 | WARNING  | order_agent.heads.livekit.stt_chain:_on_availability:71 - Speech recognition moved from deepgram to local Whisper for this call: credit used up
2026-12-17 12:00:39.000 | DEBUG    | order_agent.heads.livekit.local_stt:_heard:103 - Transcription (local): [Fourth.]
2026-12-17 12:00:40.000 | INFO     | x:y:1 - Turn latency: 6.00s
2026-12-17 12:00:40.001 | INFO     | x:y:2 - Turn latency part: EOU n/a, STT 2.80s, LLM TTFT 1.0s, TTS TTFB 0.30s
2026-12-17 12:00:50.000 | INFO     | x:y:1 - Turn latency: 2.00s
2026-12-17 12:00:50.001 | INFO     | x:y:2 - Turn latency part: EOU 0.4s, STT n/a, LLM TTFT 1.0s, TTS TTFB 0.30s
"""


def test_turns_from_a_log_carry_their_recogniser():
    turns = sc.parse_log(LOG.splitlines())
    assert [(t.recogniser, t.stt, t.reply) for t in turns] == [
        ("whisper", 2.4, 5.0), ("deepgram", 0.6, 3.0), ("deepgram", 0.8, 4.0), ("whisper", 2.8, 6.0),
        ("whisper", None, 2.0)]  # a turn with no transcription line of its own keeps the last recogniser


def test_median_delays_per_recogniser():
    delays = sc.median_delays(sc.parse_log(LOG.splitlines()))
    assert delays["deepgram"].turns == 2 and delays["deepgram"].stt == pytest.approx(0.7) and delays["deepgram"].reply == 3.5
    assert delays["whisper"].turns == 3 and delays["whisper"].stt == pytest.approx(2.6) and delays["whisper"].reply == 5.0


def test_a_log_without_turns_gives_nothing():
    assert sc.parse_log(["nothing here"]) == [] and sc.median_delays([]) == {}


# --- review I1: numbers are read as the agent reads them, so a recogniser that writes words is not marked down


@pytest.mark.parametrize("heard", ["The fee is one fifty.", "one hundred and fifty", "150.00 rupees", "1,50 or 150"])
def test_a_number_said_in_words_or_with_decimals_is_the_same_amount(heard):
    assert sc.numbers_right(sc.normalise("the fee is 150"), heard) == (1, 1)


def test_one_fifty_fourteen_fifty_and_a_hundred():
    assert sc.numbers_right(["150"], "one fifty") == (1, 1)
    assert sc.numbers_right(["1450"], "fourteen fifty") == (1, 1)
    assert sc.numbers_right(["100"], "a hundred rupees") == (1, 1)
    assert sc.numbers_right(["1000"], "thousand") == (1, 1)
    assert sc.numbers_right(["2500"], "2.5k") == (1, 1)
    assert sc.numbers_right(["650"], "six fifty") == (1, 1)  # the agent reads it as 650 too


def test_a_wrong_number_is_still_wrong_and_an_amount_counts_once():
    assert sc.numbers_right(["150"], "one forty") == (0, 1)
    assert sc.numbers_right(["150", "150"], "one fifty") == (1, 2)
    assert sc.numbers_right(["150", "150"], "150 and 150") == (2, 2)


def test_score_clip_reads_numbers_as_amounts():
    clip = sc.score_clip("c", "the fee is 650 rupees", "the fee is six fifty rupees", [], secs=1)
    assert clip.numbers == (1, 1)


def test_a_dish_that_contains_another_counts_once():
    phrases = sc.menu_phrases(["chicken tikka", "chicken tikka masala"])
    ref = sc.normalise("one chicken tikka masala")
    assert sc.dish_names_right(ref, sc.normalise("one chicken tikka masala"), phrases) == (1, 1)
    assert sc.dish_names_right(ref, sc.normalise("one chicken tikka"), phrases) == (0, 1)


def test_a_set_with_no_reference_words_has_no_error_rate_but_counts_inserted_words():
    t = sc.total([sc.score_clip("a", "", "hello there", [], secs=1)])
    assert t.ref_words == 0 and t.errors == 2 and t.wer_text() == "n/a (2 words heard)"
    assert sc.total([sc.score_clip("a", "one two", "one", [], secs=1)]).wer_text() == "50.0%"
