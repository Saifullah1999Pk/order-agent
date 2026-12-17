"""Scoring two speech recognisers on the same audio (spec 013, plan "Comparison"): pure logic, no model and no network.

- ``phone_quality``: what a phone line does to audio: 8 kHz sampling and G.711 mu-law, then back to 16 kHz.
- ``normalise``: a transcript as comparable tokens: case, punctuation and "Rs"/"rupees" dropped, "1,450" as 1450, and
  number words as digits ("one thousand four hundred fifty" -> 1450). "six fifty" stays two numbers (6 and 50): it can
  also be 650, and a reference written the same way scores both recognisers alike.
- ``numbers_right`` and ``dish_names_right``: each number, and each menu dish name, in the reference that the
  hypothesis has too (as often as the reference has it). ``word_errors``: word-level edit distance.
- ``parse_log`` and ``median_delays``: the per-turn delays in a call's log, grouped by the recogniser that heard the turn.

evaltools may not import the heads, so the log patterns of heads/livekit/latency.py and stt_chain.py are repeated here
(tests/test_stt_compare.py pins them).
"""

from __future__ import annotations

import re
import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import numpy as np

from order_agent.model.spoken_numbers import amounts_in

# --- phone quality

_BIAS = 0x84
_CLIP = 32635
LOWPASS_HZ = 3400.0
_TAPS = 101


def mulaw_encode(samples: np.ndarray) -> np.ndarray:
    """G.711 mu-law bytes of 16-bit linear samples."""
    x = np.asarray(samples, dtype=np.int32)
    negative = x < 0
    magnitude = np.minimum(np.abs(x), _CLIP) + _BIAS
    exponent = np.clip(np.floor(np.log2(magnitude)).astype(np.int32) - 7, 0, 7)
    mantissa = (magnitude >> (exponent + 3)) & 0x0F
    return (~((negative.astype(np.int32) << 7) | (exponent << 4) | mantissa) & 0xFF).astype(np.uint8)


def mulaw_decode(data: np.ndarray) -> np.ndarray:
    """16-bit linear samples of G.711 mu-law bytes."""
    u = ~np.asarray(data, dtype=np.int32) & 0xFF
    exponent, mantissa = (u >> 4) & 0x07, u & 0x0F
    value = (((mantissa << 3) + _BIAS) << exponent) - _BIAS
    return np.where(u & 0x80, -value, value).astype(np.int16)


def _lowpass(x: np.ndarray, cutoff_hz: float, rate: int) -> np.ndarray:
    n = np.arange(_TAPS) - (_TAPS - 1) / 2
    taps = np.sinc(2 * cutoff_hz / rate * n) * np.hamming(_TAPS)
    taps /= taps.sum()
    return np.convolve(x, taps, mode="same")


def phone_quality(samples: np.ndarray) -> np.ndarray:
    """16 kHz float samples in [-1, 1] as a phone line returns them: band-limited to 3.4 kHz, 8 kHz sampled, mu-law
    quantised, then back at 16 kHz (the same length)."""
    x = np.asarray(samples, dtype=np.float64)
    if x.size == 0:
        return x.astype(np.float32)
    narrow = _lowpass(x, LOWPASS_HZ, 16000)[::2]
    ints = np.clip(np.round(narrow * 32768), -32768, 32767).astype(np.int16)
    decoded = mulaw_decode(mulaw_encode(ints)).astype(np.float64) / 32768
    wide = np.interp(np.arange(x.size) / 2, np.arange(decoded.size), decoded)
    return wide.astype(np.float32)


def resample(samples: np.ndarray, from_rate: int, to_rate: int = 16000) -> np.ndarray:
    """Samples at another rate (a low-pass first when going down, so nothing folds back)."""
    x = np.asarray(samples, dtype=np.float64)
    if from_rate == to_rate or x.size == 0:
        return x.astype(np.float32)
    if to_rate < from_rate:
        x = _lowpass(x, 0.45 * to_rate, from_rate)
    positions = np.arange(int(round(x.size * to_rate / from_rate))) * from_rate / to_rate
    return np.interp(positions, np.arange(x.size), x).astype(np.float32)


# --- text

_UNITS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine".split())}
_TEENS = {w: 10 + i for i, w in enumerate(
    "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 20 + 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
_SCALES = {"hundred": 100, "thousand": 1000}
_NUMBER_WORDS = {**_UNITS, **_TEENS, **_TENS, **_SCALES}
_DROPPED = {"rs", "rupee", "rupees", "pkr"}
_TOKEN = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?|[a-z']+")


def _joins(total: int, cur: int, word: str) -> bool:
    """Whether this number word goes on the number being read (else it starts another one)."""
    if word == "hundred":
        return 0 < cur < 100
    if word == "thousand":
        return cur > 0
    after_thousands = cur == 0 and total > 0
    after_hundreds = cur >= 100 and cur % 100 == 0
    if word in _UNITS:
        return word != "zero" and (after_thousands or after_hundreds or (cur >= 20 and cur % 10 == 0))
    return after_thousands or after_hundreds  # teens and tens


def _read_number(words: list[str], start: int) -> tuple[int, int]:
    """The number spelled by the words from ``start`` on, and where it ends."""
    total, cur, i = 0, 0, start
    while i < len(words):
        word = words[i]
        if (word == "and" and i > start and i + 1 < len(words) and words[i + 1] in _NUMBER_WORDS
                and (total or cur >= 100)):
            i += 1
            continue
        if word not in _NUMBER_WORDS or (i > start and not _joins(total, cur, word)):
            break
        if i == start and word in _SCALES:  # "a hundred", "thousand": one of them
            cur = 1
        if word == "hundred":
            cur *= 100
        elif word == "thousand":
            total, cur = total + cur * 1000, 0
        else:
            cur += _NUMBER_WORDS[word]
        i += 1
    return total + cur, i


def normalise(text: str) -> list[str]:
    """Comparable tokens: lower case, no punctuation, digits for numbers, "Rs"/"rupees" dropped."""
    words = [re.sub(r"\.0+$", "", w.replace(",", "")) if w[0].isdigit() else w
             for w in _TOKEN.findall(text.lower().replace("-", " "))]
    out: list[str] = []
    i = 0
    while i < len(words):
        word = words[i]
        if word == "a" and i + 1 < len(words) and words[i + 1] in _SCALES:  # "a hundred" is 100
            i += 1
            continue
        if word in _DROPPED:
            i += 1
        elif word in _NUMBER_WORDS:
            value, i = _read_number(words, i)
            out.append(str(value))
        else:
            out.append(word)
            i += 1
    return out


# --- scores


def _is_number(token: str) -> bool:
    return token[0].isdigit()


def numbers_right(reference: Sequence[str], hypothesis: Sequence[str] | str) -> tuple[int, int]:
    """(numbers of the reference the hypothesis has, numbers in the reference), each counted as often as said.

    A number counts as heard when the hypothesis has it as a digit token, or when the agent's own reader
    (model/spoken_numbers.amounts_in) finds that amount in it: "one fifty", "a hundred", "1450.00" and "2.5k" read the
    same whichever recogniser wrote them. Given text, the hypothesis is read as it is; given tokens, joined."""
    text = hypothesis if isinstance(hypothesis, str) else " ".join(hypothesis)
    heard: dict[str, int] = {}
    for token in normalise(text):
        if _is_number(token):
            heard[token] = heard.get(token, 0) + 1
    meant = {format(a.normalize(), "f") for a in amounts_in(text)}  # plain digits: 150, not 1.5E+2
    used: set[str] = set()
    found = count = 0
    for token in reference:
        if not _is_number(token):
            continue
        count += 1
        if heard.get(token, 0) > 0:
            heard[token] -= 1
            used.add(token)
            found += 1
        elif token in meant and token not in used:
            used.add(token)
            found += 1
    return found, count


_RUN_TOKEN = re.compile(r"\d[\d,]*(?:\.\d+)?|[a-z]+")
_SCALE_WORDS = {"k", "hundred", "thousand", "lakh", "lakhs", "lac", "lacs", "million", "crore", "crores"}


def number_runs(text: str) -> list[str]:
    """The spoken numbers of a text, one string each: every digit group (with a following "k" or "lakh"), and every run
    of number words ("six fifty", "one hundred and fifty"); "and" joins words only after a hundred or a thousand."""
    tokens = _RUN_TOKEN.findall(text.lower().replace("-", " "))
    runs: list[list[str]] = []
    current: list[str] | None = None
    for token in tokens:
        in_digits = current is not None and current[0][0].isdigit()
        if token[0].isdigit():
            current = [token]
            runs.append(current)
        elif token in _SCALE_WORDS and in_digits:  # "2.5 k", "3 lakh"
            current.append(token)
        elif token in _NUMBER_WORDS or token in _SCALE_WORDS:
            if current is None or in_digits:
                current = []
                runs.append(current)
            current.append(token)
        elif token == "and" and current and not in_digits and current[-1] in _SCALES:
            current.append(token)
        else:
            current = None
    return [" ".join(run[:-1] if run[-1] == "and" else run) for run in runs]


def numbers_right_strict(reference: Sequence[str], hypothesis: str) -> tuple[int, int]:
    """Like numbers_right, but each spoken number run of the hypothesis has one reading and is used up by the
    reference number it matches: "one fifty" is 150 or 1, not both, and "six fifty and six fifty" is two prices."""
    readings = [{format(a.normalize(), "f") for a in amounts_in(run)} for run in number_runs(hypothesis)]
    found = count = 0
    for token in reference:
        if not _is_number(token):
            continue
        count += 1
        for i, options in enumerate(readings):
            if token in options:
                del readings[i]
                found += 1
                break
    return found, count


def menu_phrases(names: Iterable[str]) -> list[list[str]]:
    """Menu names as token lists, sizes in brackets dropped, each once."""
    seen: dict[tuple[str, ...], None] = {}
    for name in names:
        tokens = tuple(normalise(re.sub(r"\([^)]*\)", " ", name)))
        if tokens:
            seen[tokens] = None
    return [list(t) for t in seen]


def _consume(tokens: Sequence[str], phrase: Sequence[str], taken: list[bool]) -> int:
    """How many times the phrase occurs in tokens on tokens not yet taken; those are taken."""
    n, hits, i = len(phrase), 0, 0
    while i <= len(tokens) - n:
        if list(tokens[i:i + n]) == list(phrase) and not any(taken[i:i + n]):
            taken[i:i + n] = [True] * n
            hits += 1
            i += n
        else:
            i += 1
    return hits


def dish_names_right(reference: Sequence[str], hypothesis: Sequence[str], phrases: Iterable[Sequence[str]]) -> tuple[int, int]:
    """(dish names of the reference the hypothesis has, dish names in the reference), as often as said. The longest
    names go first and use up their words, so "chicken tikka masala" is one dish, not also "chicken tikka"."""
    ref_taken, hyp_taken = [False] * len(reference), [False] * len(hypothesis)
    found = count = 0
    for phrase in sorted(phrases, key=len, reverse=True):
        said = _consume(reference, phrase, ref_taken)
        count += said
        found += min(said, _consume(hypothesis, phrase, hyp_taken))
    return found, count


def word_errors(reference: Sequence[str], hypothesis: Sequence[str]) -> tuple[int, int]:
    """(substitutions + deletions + insertions, words in the reference): the word-level edit distance."""
    previous = list(range(len(hypothesis) + 1))
    for i, ref_word in enumerate(reference, 1):
        row = [i]
        for j, hyp_word in enumerate(hypothesis, 1):
            row.append(min(previous[j] + 1, row[j - 1] + 1, previous[j - 1] + (ref_word != hyp_word)))
        previous = row
    return previous[-1], len(reference)


@dataclass
class ClipScore:
    clip: str
    reference: str
    hypothesis: str
    numbers: tuple[int, int]
    dishes: tuple[int, int]
    errors: int
    ref_words: int
    secs: float
    numbers_strict: tuple[int, int] = (0, 0)


def score_clip(clip: str, reference: str, hypothesis: str, phrases: Iterable[Sequence[str]], *, secs: float) -> ClipScore:
    ref, hyp = normalise(reference), normalise(hypothesis)
    errors, words = word_errors(ref, hyp)
    return ClipScore(clip, reference, hypothesis, numbers_right(ref, hypothesis), dish_names_right(ref, hyp, list(phrases)),
                     errors, words, secs, numbers_right_strict(ref, hypothesis))


@dataclass
class Total:
    clips: int = 0
    numbers: tuple[int, int] = (0, 0)
    numbers_strict: tuple[int, int] = (0, 0)
    dishes: tuple[int, int] = (0, 0)
    errors: int = 0
    ref_words: int = 0
    secs: float = 0.0

    @property
    def wer(self) -> float:
        return self.errors / self.ref_words if self.ref_words else 0.0

    def wer_text(self) -> str:
        """The error rate as shown; with no reference words (silent clips) none, and the words heard instead."""
        return f"{self.wer:.1%}" if self.ref_words else f"n/a ({self.errors} words heard)"


def total(scores: Iterable[ClipScore]) -> Total:
    t = Total()
    for s in scores:
        t.clips += 1
        t.numbers = (t.numbers[0] + s.numbers[0], t.numbers[1] + s.numbers[1])
        t.numbers_strict = (t.numbers_strict[0] + s.numbers_strict[0], t.numbers_strict[1] + s.numbers_strict[1])
        t.dishes = (t.dishes[0] + s.dishes[0], t.dishes[1] + s.dishes[1])
        t.errors += s.errors
        t.ref_words += s.ref_words
        t.secs += s.secs
    return t


def disagree(a: ClipScore, b: ClipScore) -> bool:
    """Whether the two recognisers got a different number of the clip's numbers or dish names right."""
    return a.numbers[0] != b.numbers[0] or a.dishes[0] != b.dishes[0]


# --- delays from call logs

_TURN = re.compile(r"Turn latency: ([\d.]+)s")
_PART = re.compile(  # heads/livekit/latency.py PART_RE
    r"Turn latency part: EOU (?:([\d.]+)s|n/a), STT (?:([\d.]+)s|n/a), LLM TTFT (?:([\d.]+)s|n/a), "
    r"TTS TTFB (?:([\d.]+)s|n/a)")
_HEARD = re.compile(r"Transcription \((deepgram|local|whisper)\):")  # stt_chain.py and local_stt.py
_MOVED = re.compile(r"Speech recognition moved from deepgram to local Whisper")


@dataclass
class Turn:
    recogniser: str
    reply: float  # the caller stopped speaking -> the agent started
    stt: float | None = None


def parse_log(lines: Iterable[str]) -> list[Turn]:
    """The turns in a call's log. A turn belongs to the recogniser of the last transcript line before it (or of the
    last move to Whisper); before any, "unknown"."""
    turns: list[Turn] = []
    current = "unknown"
    for line in lines:
        if heard := _HEARD.search(line):
            current = "deepgram" if heard.group(1) == "deepgram" else "whisper"
        elif _MOVED.search(line):
            current = "whisper"
        elif turn := _TURN.search(line):
            turns.append(Turn(current, float(turn.group(1))))
        elif (part := _PART.search(line)) and turns:
            turns[-1].stt = float(part.group(2)) if part.group(2) is not None else None
    return turns


@dataclass
class Delays:
    turns: int
    stt: float | None
    reply: float


def median_delays(turns: Iterable[Turn]) -> dict[str, Delays]:
    """Per recogniser: the number of turns and the medians of recognition (STT) and of the whole reply."""
    groups: dict[str, list[Turn]] = {}
    for turn in turns:
        groups.setdefault(turn.recogniser, []).append(turn)
    out = {}
    for name, group in groups.items():
        stts = [t.stt for t in group if t.stt is not None]
        out[name] = Delays(len(group), statistics.median(stts) if stts else None,
                           statistics.median(t.reply for t in group))
    return out
